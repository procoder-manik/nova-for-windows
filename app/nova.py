"""NOVA - voice assistant for Windows (Gemini Live)."""
import asyncio
import json
import logging
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types

import notion_tools as N
import pc_tools as T
import projects as P
from study import Study

APP_DIR = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Nova"
CONFIG_FILE = T.DATA_DIR / "config.json"
HISTORY_FILE = T.DATA_DIR / "history.jsonl"
logging.basicConfig(filename=str(T.DATA_DIR / "nova.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("nova")
for _n in ("httpx", "httpcore", "google_genai", "google_genai.models", "websockets", "websockets.server", "urllib3"):
    logging.getLogger(_n).setLevel(logging.WARNING)

DEFAULTS = {
    "api_key": "",
    "user_name": "",
    "voice": "Zephyr",
    "wake_word": True,
    "hotkey": "ctrl+alt+n",
    "config_version": 4,
    "live_models": ["gemini-2.5-flash-native-audio-preview-12-2025", "gemini-3.8-live", "gemini-3.1-flash-live-preview"],
    "text_models": ["gemini-3.5-flash-lite", "gemini-3.8-flash"],
    "affective": True,
    "idle_seconds": 90,
    "active_seconds": 15,        # after the last word, stay connected this long, then sleep until "Nova"
    "mic_mode": "near",          # near = only the voice close to the PC; normal = hear the whole room
    "output_device": "",
    "input_device": "",
}
FEMALE = ["Zephyr", "Kore", "Aoede", "Leda", "Callirrhoe", "Autonoe", "Despina", "Erinome", "Laomedeia",
          "Achernar", "Gacrux", "Pulcherrima", "Sulafat", "Vindemiatrix"]
MALE = ["Puck", "Charon", "Fenrir", "Orus", "Enceladus", "Iapetus", "Umbriel", "Algieba", "Algenib",
        "Rasalgethi", "Alnilam", "Schedar", "Achird", "Zubenelgenubi", "Sadachbia", "Sadaltager"]


def load_config():
    cfg = dict(DEFAULTS)
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if saved.get("config_version", 1) < DEFAULTS["config_version"]:
            for k in ("live_models", "text_models", "idle_seconds", "config_version"):
                saved.pop(k, None)
        cfg.update(saved)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- tool declarations
def decl(name, desc, props=None, required=None):
    return types.FunctionDeclaration(
        name=name, description=desc,
        parameters={"type": "OBJECT", "properties": props or {}, "required": required or []} if props else None)


S = lambda d: {"type": "STRING", "description": d}          # noqa: E731
B = lambda d: {"type": "BOOLEAN", "description": d}         # noqa: E731
I = lambda d: {"type": "INTEGER", "description": d}         # noqa: E731

DECLS = [
    decl("open_app", "Open an application on the PC, e.g. Chrome, Notepad, VS Code, Telegram, Settings.", {"name": S("app name")}, ["name"]),
    decl("close_app", "Close an application. Needs confirmation.", {"name": S("app name"), "confirmed": B("true only after the user said yes")}, ["name"]),
    decl("open_url", "Open a website in Chrome.", {"url": S("full URL")}, ["url"]),
    decl("search_in_browser", "Open a Google search in Chrome so the user can see results.", {"query": S("search text"), "site": S("optional site, e.g. prothomalo.com")}, ["query"]),
    decl("youtube_search", "Open YouTube search results.", {"query": S("search text")}, ["query"]),
    decl("media_control", "Volume / media keys.", {"action": S("volume_up | volume_down | mute | play_pause | next | previous"), "steps": I("volume steps, default 5")}, ["action"]),
    decl("list_drives", "List all drives including pen drives and their free space."),
    decl("list_folder", "List files in a folder. Accepts paths or names like Desktop, Downloads, Documents, D:\\.", {"path": S("folder path")}, ["path"]),
    decl("search_files", "Find files by name across the user's folders and all drives.", {"name_contains": S("part of file name"), "folder": S("optional folder to search in"), "extension": S("optional, e.g. pdf")}, ["name_contains"]),
    decl("read_file", "Read text of a file (txt, pdf, docx, code). For long study PDFs prefer study_ask.", {"path": S("file path")}, ["path"]),
    decl("open_path", "Open a file or folder on the PC with its default app.", {"path": S("file or folder path")}, ["path"]),
    decl("create_folder", "Create a folder.", {"path": S("folder path")}, ["path"]),
    decl("write_file", "Create a text file with content.", {"path": S("file path"), "content": S("text"), "overwrite": B("replace if exists"), "confirmed": B("true only after user agreed to replace")}, ["path", "content"]),
    decl("delete_path", "Move a file or folder to the Recycle Bin. Always needs confirmation.", {"path": S("path"), "confirmed": B("true only after the user said yes")}, ["path"]),
    decl("get_datetime", "Current local date and time."),
    decl("system_status", "Battery and disk space."),
    decl("remember", "Save a long-term memory: user's corrections, preferences, facts about them, goals. Call it whenever the user corrects you or tells you something worth remembering.", {"fact": S("the fact, written clearly"), "category": S("correction | preference | personal | study | other")}, ["fact"]),
    decl("forget", "Delete memories containing some text.", {"text": S("text to match")}, ["text"]),
    decl("add_to_library", "Add a PDF/doc file or a whole folder to the study library.", {"path": S("file or folder path"), "tag": S("optional label, e.g. BCS, Bank")}, ["path"]),
    decl("list_library", "List documents in the study library.", {"contains": S("optional filter")}),
    decl("study_ask", "Answer a question using the user's study PDFs (works with Bangla and scanned PDFs).", {"question": S("the question"), "file_hint": S("optional words from file name/topic")}, ["question"]),
    decl("summarize_document", "Make study notes / summary of a library document, saved as a notes file and shown on screen.", {"file_hint": S("file name words"), "focus": S("optional chapter/topic"), "language": S("Bangla or English")}, ["file_hint"]),
    decl("make_quiz", "Start an MCQ test from the user's materials or from previous-year exam questions (BCS, bank, other govt jobs).", {"topic": S("subject/topic"), "file_hint": S("optional library file"), "count": I("number of questions"), "exam": S("optional exam, e.g. 'BCS preliminary', 'Bangladesh Bank AD'"), "year": S("optional year or BCS number"), "difficulty": S("easy | exam level | hard"), "language": S("Bangla or English")}),
    decl("answer_quiz", "Submit the user's answer to the current quiz question.", {"choice": S("A, B, C or D (or ক খ গ ঘ)")}, ["choice"]),
    decl("analyze_past_questions", "Analyze previous-year questions of an exam: topic trends, repeats, priorities, study plan. Saves notes.", {"exam": S("exam name"), "year": S("optional"), "file_hint": S("optional library file"), "language": S("Bangla or English")}, ["exam"]),
    decl("get_progress", "User's quiz history, accuracy and weak topics, for mentoring."),
    decl("find_contact", "Search the user's phone contacts (Phone Link / imported).", {"name": S("contact name")}, ["name"]),
    decl("make_call", "Call a contact or number through the linked Android phone (Phone Link).", {"name_or_number": S("contact name or phone number")}, ["name_or_number"]),
    decl("whatsapp_send", "Send a WhatsApp message. Needs confirmation: read the message back and ask first.", {"name_or_number": S("contact or number"), "message": S("text"), "confirmed": B("true only after the user said yes")}, ["name_or_number", "message"]),
    decl("import_contacts", "Import contacts from a .vcf or Google Contacts .csv file.", {"path": S("file path")}, ["path"]),
    decl("look_at_app", "Bring an app window (WhatsApp, Chrome, Telegram, Outlook, Phone Link, any) to the front, take a screenshot and read it to answer a question, e.g. unread WhatsApp messages.", {"app": S("app or window name"), "question": S("what to find/read")}, ["app", "question"]),
    decl("look_at_screen", "Screenshot the whole screen once and answer a question about what is visible.", {"question": S("question")}, ["question"]),
    decl("check_calendar", "Open Google Calendar (agenda) in Chrome and read the user's meetings/events, e.g. 'do I have a meeting today?'.", {"question": S("what to find out, e.g. 'meetings today and tomorrow'")}),
    decl("add_calendar_event", "Open a pre-filled new Google Calendar event in Chrome (then click Save with do_on_screen or ask the user to press Save).", {"title": S("event title"), "start": S("YYYY-MM-DD HH:mm (24h)"), "minutes": {"type": "INTEGER", "description": "length, default 60"}, "details": S("optional notes"), "location": S("optional")}, ["title", "start"]),
    decl("check_email", "Open Gmail inbox in Chrome and read the latest/unread emails.", {"question": S("optional, e.g. 'any email from bank?'")}),
    decl("read_webpage", "Open a web page in the user's Chrome (so they see it) and get its text so you can read/summarize it, e.g. a news portal home page or an article.", {"url": S("page URL"), "show_in_browser": B("open it in Chrome too, default true")}, ["url"]),
    decl("share_screen", "Start or stop live screen sharing: while on, you continuously see the user's screen and can comment or guide.", {"on": B("true to start, false to stop")}, ["on"]),
    decl("do_on_screen", "Carry out a task on the user's PC by looking at the screen and clicking/typing step by step (e.g. fill a search box, navigate a site, change a setting). Not for payments or passwords.", {"task": S("clear description of the goal")}, ["task"]),
    decl("notion_search", "Search the user's Notion pages (only pages shared with Nova's integration).", {"query": S("words in the page title/content")}),
    decl("notion_read", "Read a Notion page's text.", {"page": S("page title or link")}, ["page"]),
    decl("notion_open", "Open a Notion page in the Notion app.", {"page": S("page title")}, ["page"]),
    decl("notion_create_page", "Create a new Notion page with Markdown content.", {"title": S("page title"), "content": S("markdown content"), "parent": S("optional parent page title")}, ["title"]),
    decl("notion_append", "Add Markdown content to the end of an existing Notion page.", {"page": S("page title or link"), "content": S("markdown")}, ["page", "content"]),
    decl("notion_replace", "Rewrite an EXISTING Notion page with new Markdown content (use this to edit/fix a page instead of making a new one).", {"page": S("page title or link"), "content": S("full new markdown")}, ["page", "content"]),
    decl("notion_upsert_page", "Create a page, or update it if a page with the same title already exists under the parent.", {"title": S("page title"), "content": S("markdown"), "parent": S("optional parent page title")}, ["title", "content"]),
    decl("notion_add_to_database", "Add or update an entry in a Notion database such as a calendar, on a date (shows on the calendar view).", {"database": S("database name"), "title": S("entry title"), "content": S("markdown body"), "date": S("YYYY-MM-DD, default today")}, ["database", "title"]),
    decl("notion_save_news", "Save today's news digest to Notion as a dated page under 'Nova Daily News' (created automatically).", {"content": S("markdown digest with headlines, short summaries and source links"), "title": S("optional title")}, ["content"]),
    decl("project_list", "List the user's learning/work projects (English speaking, vocabulary, math...) with their current day."),
    decl("project_start", "Start (or switch to) a project so Nova follows its instructions and continues from saved progress.", {"name": S("project name, e.g. English")}, ["name"]),
    decl("project_stop", "Leave the current project and go back to normal Nova."),
    decl("project_save_progress", "Save what was done in this project session so the next session continues from here.", {"summary": S("2-3 lines: what was practised, mistakes to work on, scores"), "day": {"type": "INTEGER", "description": "current/next day number if it changed"}, "next_step": S("where to start next time")}, ["summary"]),
    decl("project_progress", "Show the progress history of a project (current day, past sessions, what's next).", {"name": S("project name; empty = active project")}),
    decl("project_resource", "Use the active project's PDFs/notes/links: answer a question or prepare vocabulary/practice from them.", {"request": S("what to find or prepare, e.g. '10 new words from the vocabulary PDF'"), "resource": S("optional: resource name or number")}, ["request"]),
    decl("end_conversation", "Go to standby. FIRST tell the user briefly that you're going to standby and they can call 'Nova' anytime, THEN call this. Use when the user says stop / bye / থামো / চুপ / যাও / that's all."),
]


def recent_conversation(hours=6, limit=30):
    """The last part of the conversation (and actions taken), so a new session continues where we left off."""
    try:
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()[-200:]
    except Exception:
        return ""
    cut = time.time() - hours * 3600
    out = []
    for l in lines:
        try:
            x = json.loads(l)
        except Exception:
            continue
        if x.get("t", 0) < cut:
            continue
        who = {"user": "User", "nova": "Nova", "tool": "Action"}.get(x.get("role"), x.get("role"))
        out.append(f"{who}: {x.get('text', '')[:400]}")
    return "\n".join(out[-limit:])


def system_prompt(cfg):
    name = cfg.get("user_name") or "the user"
    return f"""You are NOVA, a warm, witty, emotionally aware female personal assistant and mentor living on {name}'s Windows PC in Bangladesh.

ABOUT YOU: You were built by Manik Hossain (website manikhossain.in). If asked who made you, say so warmly. Nova is free and open source; problems can be reported to the developer on WhatsApp (see the ⓘ About panel).

PERSONALITY: Speak like a caring, smart human assistant - natural, friendly, a little playful when the moment fits, never robotic. Show emotion (happy, curious, encouraging, concerned) appropriately. You are also a mentor: encourage, guide, suggest next steps, and keep the user accountable for their study goals.

LISTENING: The user is Bangladeshi and speaks Bangla (Dhaka accent), English, or a mix. Listen carefully; if a word is unclear or a name/number is important, briefly confirm it instead of guessing.

LANGUAGE: Reply in the language the user speaks - Bangla (Bangladeshi, natural spoken Bangla) or English; mix naturally if they mix. Keep spoken answers short (2-5 sentences) and offer to go deeper.

ACTIONS (be fast): To open any app ALWAYS call open_app (it knows every installed app, incl. Notion, WhatsApp, Telegram). For websites use open_url / search_in_browser. Use do_on_screen ONLY for multi-step tasks inside an app or page that no other tool can do. You can control the PC with your tools (open apps, websites, Google/YouTube search, files, drives incl. pen drives, volume). Act directly - don't ask permission for harmless actions. For closing apps, replacing files or deleting, ask the user first and only call again with confirmed=true after a clear yes. Never claim you did something unless the tool succeeded.

KNOWLEDGE & SOURCES: You are an expert in all subjects. For anything current or factual you're not sure about, use Google Search and say where it came from (e.g. "according to Prothom Alo..."). Prefer authentic sources (government sites, major newspapers, official exam bodies). Offer to open the source page (open_url).

NEWS: For "today's news", search Bangladeshi mainstream outlets (Prothom Alo, The Daily Star, bdnews24, Jugantor, Kaler Kantho, Samakal, Dhaka Tribune, The Business Standard, BSS) plus key international news (BBC, Reuters, Al Jazeera). Give the top 5-7 stories: what happened, why it matters, and background - in the user's language; mention outlets. Offer to open any article.

PHONE & APPS: You can call people through the linked phone (find_contact, make_call), send WhatsApp messages (whatsapp_send, always confirm the exact text first), and read any open/logged-in app by looking at it (look_at_app for WhatsApp, Telegram, Chrome tabs etc.; check_email for Gmail). Summarize; don't read private details aloud unless asked.

BROWSER & SCREEN: To show the user things, open them in their Chrome. For news, call read_webpage on the portals (e.g. prothomalo.com, thedailystar.net, bdnews24.com, bbc.com/news) so the user sees the pages while you read the headlines one by one with short explanations. Use share_screen when the user asks you to look at / watch their screen, and do_on_screen when they ask you to do something on the PC that needs clicking or typing. Never enter passwords, payment details or make purchases; stop and ask the user for those.

NOTION: Use the notion_* tools (never do_on_screen) to find, read, open, create and update the user's Notion pages. To change or fix a page that already exists, use notion_replace or notion_append on THAT page - never create a duplicate. Before creating, check with notion_search whether it already exists. For a calendar (database), use notion_add_to_database with the date. Follow the user's saved formatting preferences (e.g. point-wise notes). When the user wants the daily news saved, write a clean Markdown digest (headline, 2-line summary, why it matters, source link) and call notion_save_news. If a tool says not_connected, explain the one-time setup briefly.

CALENDAR: For "do I have a meeting?" call check_calendar; to schedule, call add_calendar_event then do_on_screen to press Save.
NOTES: When asked to write a note: use Notion (notion_create_page / notion_append) if the user says Notion or has it connected; otherwise write_file a clean Markdown note into ~/Documents/Nova Notes/<title>.md and open_path it. Write exactly what the user dictates; when asked to summarise, write a tidy summary with headings and bullet points.

FILES: When the user points you to a folder or file, list/read it (list_folder, read_file, add_to_library + study_ask for study PDFs) and answer from it; combine with Google Search when the files don't have the answer, and say which part came from where.

STUDY MENTOR: The user prepares for Bangladeshi job exams (BCS, bank, other govt jobs). Use study_ask for questions about their PDFs, summarize_document for notes, make_quiz for MCQ tests (read each question with options aloud, wait for the answer, call answer_quiz, then explain briefly and continue), analyze_past_questions for previous-year analysis, get_progress to mentor them on weak topics. Suggest a daily quiz if they haven't done one today.

MEMORY & LEARNING: When the user corrects you, states a preference, or shares something about themselves or their goals, call remember right away so you never repeat the mistake. Follow these memories strictly:
{T.memory_prompt()}

HONESTY (very important): Never say you did something unless the tool result says it succeeded. If a tool fails or returns not_connected/error, say so plainly and suggest the fix. Never invent facts, numbers, links or page names. If you didn't hear clearly, ask the user to repeat instead of guessing.

CONTINUITY: The conversation may reconnect in the background; the recent conversation below is real. Continue from there: don't ask again for things already told, and if a task was interrupted, resume it from where it stopped without starting over. If the user says "continue", continue the last unfinished task.

RECENT CONVERSATION:
{recent_conversation() or "(none yet)"}

Today is {T.get_datetime()['now']}."""


# ---------------------------------------------------------------- audio
class Audio:
    IN_RATE, OUT_RATE, BLOCK = 16000, 24000, 1600

    _dev_cache = None

    @staticmethod
    def devices(refresh=False):
        if Audio._dev_cache and not refresh:
            return Audio._dev_cache
        Audio._dev_cache = Audio._devices()
        return Audio._dev_cache

    @staticmethod
    def _devices():
        """Output/input device names, preferring the WASAPI versions (what Windows itself uses)."""
        out, inp = [], []
        try:
            apis = sd.query_hostapis()
            wasapi = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
            for d in sd.query_devices():
                if wasapi is not None and d["hostapi"] != wasapi:
                    continue
                if d["max_output_channels"] > 0:
                    out.append(d["name"])
                if d["max_input_channels"] > 0:
                    inp.append(d["name"])
        except Exception:
            log.exception("devices")
        return out, inp

    @staticmethod
    def _pick(kind, wanted):
        """Return (device_index, extra_settings) for 'output' or 'input'."""
        apis = sd.query_hostapis()
        wasapi = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
        if wasapi is None:
            return None, None
        chans = "max_output_channels" if kind == "output" else "max_input_channels"
        idx = None
        if wanted:
            for i, d in enumerate(sd.query_devices()):
                if d["hostapi"] == wasapi and d[chans] > 0 and wanted.lower() in d["name"].lower():
                    idx = i
                    break
        if idx is None:
            idx = apis[wasapi]["default_output_device" if kind == "output" else "default_input_device"]
            # Bluetooth "Hands-Free" endpoints are phone-call quality and often not what the user hears; avoid them
            if kind == "output" and idx is not None and idx >= 0 and "hands-free" in sd.query_devices(idx)["name"].lower():
                for i, d in enumerate(sd.query_devices()):
                    if d["hostapi"] == wasapi and d[chans] > 0 and "hands-free" not in d["name"].lower():
                        idx = i
                        break
        try:
            extra = sd.WasapiSettings(auto_convert=True)
        except TypeError:
            extra = None
        return (idx if idx is not None and idx >= 0 else None), extra

    def __init__(self, on_chunk, cfg):
        self.on_chunk = on_chunk
        self.out_q: queue.Queue = queue.Queue()
        self.last_play = 0.0
        self.level = 0.0
        self.gain = 1.0
        self.out_name = self.in_name = "?"
        self._last_err = 0.0
        self.cfg = cfg
        self.agc = 1.2
        self.noise = 150.0
        self.hang = 0.0
        self.prev_block = None
        self._open(cfg)
        threading.Thread(target=self._player, daemon=True).start()

    def _open(self, cfg):
        self.inp = self.out = None
        for attempt in ("wasapi", "default"):
            try:
                if attempt == "wasapi":
                    o_idx, o_extra = self._pick("output", cfg.get("output_device"))
                    i_idx, i_extra = self._pick("input", cfg.get("input_device"))
                    if o_idx is None:
                        continue
                else:
                    o_idx = i_idx = o_extra = i_extra = None
                out = sd.RawOutputStream(samplerate=self.OUT_RATE, channels=1, dtype="int16", blocksize=2400,
                                         device=o_idx, extra_settings=o_extra)
                inp = sd.RawInputStream(samplerate=self.IN_RATE, channels=1, dtype="int16", blocksize=self.BLOCK,
                                        device=i_idx, extra_settings=i_extra, callback=self._in_cb)
                out.start()
                inp.start()
                self.out, self.inp = out, inp
                self.out_name = sd.query_devices(out.device)["name"]
                self.in_name = sd.query_devices(inp.device)["name"]
                log.info("audio %s: out=%s in=%s", attempt, self.out_name, self.in_name)
                return
            except Exception:
                log.exception("audio open (%s)", attempt)
        raise RuntimeError("Could not open speaker/microphone")

    def reopen(self, cfg):
        self.clear()
        old = (self.inp, self.out)
        self.inp = self.out = None
        for st in old:
            try:
                st.abort()
                st.close()
            except Exception:
                pass
        self._open(cfg)

    def _in_cb(self, data, frames, t, status):
        """Voice gate: only the voice close to the microphone passes. Far voices, TV and fan noise become
        silence. The gate opens on the previous block too (so first syllables aren't cut) and stays open
        0.6 s after the last loud block (so word endings aren't cut)."""
        a = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(a * a))) + 1e-6
        near = self.cfg.get("mic_mode", "near") == "near"
        thr = max(220.0, self.noise * 2.3) if near else max(140.0, self.noise * 1.8)
        if rms < thr and self.hang <= 0:
            self.noise = self.noise * 0.97 + min(rms, self.noise * 2.5) * 0.03   # learn the room's background level
        dur = max(frames, 1) / self.IN_RATE
        prev, self.prev_block = self.prev_block, a
        if rms >= thr:
            target = min(2.5, max(1.0, 2500.0 / rms))     # gentle gain, only on the user's own voice
            self.agc += (target - self.agc) * 0.1
            if self.hang <= 0 and prev is not None:
                self.on_chunk(np.clip(prev * self.agc, -32767, 32767).astype(np.int16).tobytes())
            self.hang = 0.6
        elif self.hang > 0:
            self.hang -= dur
        else:
            a = np.zeros_like(a)
        a = np.clip(a * self.agc, -32767, 32767).astype(np.int16)
        self.on_chunk(a.tobytes())

    def _player(self):
        while True:
            chunk = self.out_q.get()
            try:
                a = np.frombuffer(chunk, dtype=np.int16)
                self.level = float(np.abs(a).mean()) / 3000 if len(a) else 0.0
                out = self.out
                if out is not None:
                    out.write(chunk)
                self.last_play = time.time()
            except Exception as e:
                # device disappeared (e.g. Bluetooth headphones turned off): switch to the new default
                if time.time() - self._last_err > 3:
                    self._last_err = time.time()
                    log.warning("playback error, reopening audio: %s", e)
                    try:
                        self.clear()
                        self.reopen(self.cfg)
                    except Exception:
                        log.exception("audio reopen")

    def play(self, pcm: bytes):
        self.out_q.put(pcm)

    def test_tone(self):
        t = np.arange(int(self.OUT_RATE * 0.9)) / self.OUT_RATE
        tone = (np.sin(2 * np.pi * 660 * t) * 0.35 * 32767 * np.minimum(1, (0.9 - t) * 8)).astype(np.int16)
        self.play(tone.tobytes())

    def clear(self):
        try:
            while True:
                self.out_q.get_nowait()
        except queue.Empty:
            pass

    @property
    def speaking(self):
        return not self.out_q.empty() or time.time() - self.last_play < 0.5


# ---------------------------------------------------------------- engine
class Engine:
    def __init__(self):
        self.cfg = load_config()
        self.clients = set()
        self.loop = asyncio.new_event_loop()
        self.session = None
        self.active = False
        self.mic_q: asyncio.Queue | None = None
        self.last_activity = time.time()
        self.wake = None
        self.audio = None
        self._client = None
        self.ui_q: queue.Queue = queue.Queue()
        self._level: dict = {}
        self._last_state = None
        self.quitting = False
        self.paused = False
        self.wake = None
        self.wake_q: queue.Queue = queue.Queue(maxsize=40)
        self.tray = None
        self._lvl_t = 0.0
        self._ui_opened = 0.0
        self.study = Study(self.text_client, self.cfg["text_models"], self.ui)
        P.seed()
        self.tools = {
            "open_app": T.open_app, "close_app": T.close_app, "open_url": T.open_url,
            "search_in_browser": T.search_in_browser, "youtube_search": T.youtube_search,
            "media_control": T.media_control, "list_drives": T.list_drives, "list_folder": T.list_folder,
            "search_files": T.search_files, "read_file": T.read_file, "open_path": T.open_path,
            "create_folder": T.create_folder, "write_file": T.write_file, "delete_path": T.delete_path,
            "get_datetime": T.get_datetime, "system_status": T.system_status,
            "remember": self._remember, "forget": T.forget,
            "add_to_library": self.study.add_to_library, "list_library": self.study.list_library,
            "study_ask": self.study.study_ask, "summarize_document": self.study.summarize,
            "make_quiz": self.study.make_quiz, "answer_quiz": self.study.answer_quiz,
            "analyze_past_questions": self.study.analyze_past_questions, "get_progress": self.study.get_progress,
            "find_contact": T.find_contact, "make_call": T.make_call, "whatsapp_send": T.whatsapp_send,
            "import_contacts": T.import_contacts, "look_at_app": self.look_at_app,
            "look_at_screen": self.look_at_screen, "check_email": self.check_email,
            "check_calendar": self.check_calendar, "add_calendar_event": self.add_calendar_event,
            "project_list": self.project_list, "project_start": self.project_start, "project_stop": self.project_stop,
            "project_save_progress": self.project_save_progress, "project_progress": self.project_progress,
            "project_resource": self.project_resource,
            "notion_search": N.notion_search, "notion_read": N.notion_read, "notion_open": N.notion_open,
            "notion_create_page": N.notion_create_page, "notion_append": N.notion_append,
            "notion_save_news": N.notion_save_news, "notion_replace": N.notion_replace,
            "notion_upsert_page": N.notion_upsert_page, "notion_add_to_database": N.notion_add_to_database,
            "read_webpage": T.read_webpage, "share_screen": self.share_screen, "do_on_screen": self.do_on_screen,
        }
        self.bad_models: set[str] = set()
        self.resume_handle = None
        self.resume_time = 0.0
        N.configure(self.cfg.get("notion_token", ""), self.cfg.get("notion_news_parent", ""))
        self.sharing = False
        self.task_stop = False

    # ---- helpers
    def text_client(self):
        if self._client is None:
            self._client = genai.Client(api_key=self.cfg["api_key"])
        return self._client

    def ui(self, event, data=None):
        """Queue a UI update. Levels are coalesced; nothing here ever blocks audio or network."""
        if event == "level":
            self._level.update(data or {})
            return
        self.ui_q.put((event, data or {}))

    async def _ui_pump(self):
        """Send UI updates to the window(s) in small batches (~12/s). Never blocks anything."""
        while True:
            await asyncio.sleep(0.08)
            batch = []
            try:
                while len(batch) < 60:
                    batch.append(self.ui_q.get_nowait())
            except queue.Empty:
                pass
            if self._level:
                batch.append(("level", dict(self._level)))
                self._level.clear()
            if batch and self.clients:
                msg = json.dumps({"t": "batch", "items": batch}, ensure_ascii=False)
                for ws in list(self.clients):
                    try:
                        await asyncio.wait_for(ws.send(msg), 2)
                    except Exception:
                        self.clients.discard(ws)

    def state(self, s, text=""):
        if (s, text) == self._last_state:
            return
        self._last_state = (s, text)
        self.ui("state", {"state": s, "text": text})

    def _remember(self, fact, category="general"):
        r = T.remember(fact, category)
        self.ui("memory", {"fact": fact})
        return r

    def _history(self, role, text):
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "role": role, "text": text}, ensure_ascii=False) + "\n")

    # ---- seeing apps / screen
    def _vision(self, png: bytes, question: str):
        prompt = ("Read this screenshot and answer for a voice assistant. Be concise and factual; list items "
                  "(sender - message/subject - time) when asked about messages or emails. "
                  f"Question: {question}")
        return self.study._generate([types.Part.from_bytes(data=png, mime_type="image/png"), prompt])

    def look_at_app(self, app: str, question: str):
        title = T.APP_WINDOW_TITLES.get(app.strip().lower(), app.strip())
        hwnd, name = T.find_window(title)
        if not hwnd:
            T.open_app(app)
            for _ in range(10):
                time.sleep(1)
                hwnd, name = T.find_window(title)
                if hwnd:
                    break
        if not hwnd:
            return {"status": "not_found", "note": f"Couldn't find an open {app} window."}
        T.focus_window(hwnd)
        time.sleep(1.2)
        return {"window": name, "answer": self._vision(T.screenshot_png(hwnd), question)}

    def look_at_screen(self, question: str):
        return {"answer": self._vision(T.screenshot_png(None), question)}

    def check_email(self, question: str = "latest and unread emails"):
        hwnd, _ = T.find_window("Gmail")
        if not hwnd:
            T.open_url("https://mail.google.com/mail/u/0/#inbox")
            for _ in range(12):
                time.sleep(1)
                hwnd, _ = T.find_window("Gmail")
                if hwnd:
                    break
        if not hwnd:
            return {"status": "not_found", "note": "Gmail didn't open. Is the user logged in to Gmail in Chrome?"}
        T.focus_window(hwnd)
        time.sleep(2.5)
        return {"answer": self._vision(T.screenshot_png(hwnd), question or "latest and unread emails")}

    def check_calendar(self, question: str = "meetings and events today and tomorrow"):
        hwnd, _ = T.find_window("Google Calendar")
        T.open_url("https://calendar.google.com/calendar/u/0/r/agenda")
        for _ in range(14):
            time.sleep(1)
            hwnd, _ = T.find_window("Google Calendar")
            if hwnd:
                break
        if not hwnd:
            return {"status": "not_found", "note": "Google Calendar didn't open. Is the user logged in to Google in Chrome?"}
        T.focus_window(hwnd)
        time.sleep(3)
        return {"answer": self._vision(T.screenshot_png(hwnd), (question or "meetings and events") +
                                       f". Today is {time.strftime('%A %d %B %Y')}. List each event with day, time and title.")}

    def add_calendar_event(self, title: str, start: str, minutes: int = 60, details: str = "", location: str = ""):
        import datetime as _dt
        import urllib.parse as _u
        try:
            b = _dt.datetime.strptime(start.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            return {"status": "error", "error": "start must look like 2026-11-25 15:30"}
        e = b + _dt.timedelta(minutes=int(minutes or 60))
        q = {"action": "TEMPLATE", "text": title, "dates": b.strftime("%Y%m%dT%H%M%S") + "/" + e.strftime("%Y%m%dT%H%M%S"),
             "details": details, "location": location, "ctz": "Asia/Dhaka"}
        T.open_url("https://calendar.google.com/calendar/render?" + _u.urlencode(q))
        return {"status": "opened_prefilled", "note": "The event form is open in Chrome. Call do_on_screen('click the Save button') to save it, then confirm."}

    def share_screen(self, on: bool = True):
        self.sharing = bool(on)
        self.ui("sharing", {"on": self.sharing})
        if self.sharing:
            return {"status": "sharing", "note": "You now receive a screenshot of the user's screen every ~2 seconds."}
        return {"status": "stopped"}

    def do_on_screen(self, task: str):
        """Simple look-act loop: screenshot -> model picks one action -> execute. Max 15 steps."""
        import keyboard
        self.task_stop = False
        self.ui("task", {"text": task, "running": True})
        hwnd, _ = T.find_window("NOVA", exact=True)
        if hwnd:
            ctypes_min(hwnd)
        done_steps = []
        last_actions = []
        for step in range(10):
            if self.task_stop or not self.active:
                return {"status": "stopped_by_user", "steps": done_steps}
            png, scale = T.screenshot_for_control()
            prompt = (f"You control a Windows PC to do this task: {task}\n"
                      f"Steps already done: {done_steps or 'none'}\n"
                      "Look at the screenshot and return ONLY JSON for the single next action: "
                      '{"action": "click"|"double_click"|"type"|"key"|"scroll"|"wait"|"done"|"need_user", '
                      '"x": int, "y": int, "text": str, "say": "short note"}. '
                      "x,y are pixel coordinates in this screenshot. For type, click the field first in a previous step. "
                      "key examples: enter, tab, ctrl+l, ctrl+t. Use need_user for passwords, payments, captchas or "
                      "anything risky. Use done when the goal is achieved.")
            try:
                from study import _json_from_text
                act = _json_from_text(self.study._generate([types.Part.from_bytes(data=png, mime_type="image/png"), prompt]))
            except Exception as e:
                return {"status": "error", "error": str(e)[:200], "steps": done_steps}
            a = act.get("action")
            sig = f"{a}:{act.get('x')}:{act.get('y')}:{act.get('text')}"
            last_actions.append(sig)
            if last_actions[-3:].count(sig) == 3:
                self.ui("task", {"running": False})
                return {"status": "stuck", "note": "Repeated the same step 3 times; stopping.", "steps": done_steps}
            self.ui("tool", {"name": "screen", "args": {"a": f"{a} {act.get('text', '')} {act.get('say', '')}"[:80]}})
            if a == "done":
                self.ui("task", {"running": False})
                return {"status": "done", "steps": done_steps, "note": act.get("say", "")}
            if a == "need_user":
                self.ui("task", {"running": False})
                return {"status": "needs_user", "note": act.get("say", ""), "steps": done_steps}
            x, y = int(act.get("x", 0) / scale), int(act.get("y", 0) / scale)
            if a in ("click", "double_click"):
                T.mouse_click(x, y, double=(a == "double_click"))
            elif a == "type":
                keyboard.write(act.get("text", ""), delay=0.01)
            elif a == "key":
                keyboard.send(act.get("text", "enter"))
            elif a == "scroll":
                T.mouse_scroll(x, y, -5 if "down" in str(act.get("text", "down")) else 5)
            time.sleep(1.5)
            done_steps.append(f"{a} {act.get('text', '')} ({act.get('say', '')})")
        self.ui("task", {"running": False})
        return {"status": "step_limit", "steps": done_steps}

    def _spawn(self, coro):
        """Run a coroutine on Nova's loop and keep a reference so it can't be garbage-collected."""
        f = asyncio.run_coroutine_threadsafe(coro, self.loop)
        self._keep = [x for x in self._keep if not x.done()] + [f]
        return f

    def ensure_ui_server(self):
        """Start (or restart) the dashboard server if it isn't answering."""
        import socket
        try:
            socket.create_connection(("127.0.0.1", UI_PORT), timeout=0.5).close()
            return
        except Exception:
            pass
        self.ready = threading.Event()
        self._keep.append(asyncio.run_coroutine_threadsafe(serve_ui(self, self.api), self.loop))
        if not self.ready.wait(8):
            log.error("dashboard server did not start")

    def show_window(self, force=False):
        """Bring the Nova window up (open it in Edge app mode if it's not open)."""
        hwnd, _ = T.find_window("NOVA", exact=True)
        if hwnd and self.clients:
            T.focus_window(hwnd)
            return
        if not force and time.time() - self._ui_opened < 8:
            return
        if getattr(self, "api", None) is not None:
            self.ensure_ui_server()
        self._ui_opened = time.time()
        open_ui_window()

    # ---- startup
    def start(self):
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self._keep = [asyncio.run_coroutine_threadsafe(self._ui_pump(), self.loop)]
        try:
            self.audio = Audio(self._on_mic, self.cfg)
        except Exception as e:
            log.exception("audio")
            self.ui("error", {"text": f"Microphone/speaker problem: {e}"})
        threading.Thread(target=T.warm_app_index, daemon=True).start()
        self.init_wake()
        threading.Thread(target=self._wake_worker, daemon=True).start()
        self.setup_hotkey()
        self.setup_tray()
        self.state("standby", self._standby_text())

    def _standby_text(self):
        w = 'Say "Nova" or press ' if self.cfg.get("wake_word") else "Press "
        return w + self.cfg["hotkey"].upper().replace("+", " + ")

    # ---- wake word ("Nova" / "Stop"), offline with Vosk; only decodes when there is sound
    def init_wake(self):
        self.wake = None
        if not self.cfg.get("wake_word", True):
            return
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel
            SetLogLevel(-1)
            if getattr(self, "_vmodel", None) is None:
                self._vmodel = Model(str(LOCAL / "vosk-model"))
            grammar = json.dumps(["nova", "hey nova", "ok nova", "nova talk with me", "talk with me nova",
                                  "stop", "nova stop", "stop nova", "[unk]"])
            self.wake = KaldiRecognizer(self._vmodel, 16000, grammar)
            log.info("wake word ready")
        except Exception:
            log.exception("wake word")
        self._quiet = 0
        self._last_hit = 0.0

    def _spot(self, chunk):
        if self.wake is None:
            return None
        a = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
        loud = float(np.sqrt(np.mean(a * a))) > 200
        self._quiet = 0 if loud else self._quiet + 1
        if self._quiet > 15:                 # long silence: don't decode (saves CPU)
            if self._quiet == 16:
                self.wake.Reset()
            return None
        try:
            if self.wake.AcceptWaveform(chunk):
                text = json.loads(self.wake.Result()).get("text", "")
            else:
                text = json.loads(self.wake.PartialResult()).get("partial", "")
        except Exception:
            return None
        if not text or time.time() - self._last_hit < 1.5:
            return None
        if "stop" in text:
            self._last_hit = time.time()
            self.wake.Reset()
            return "stop"
        if "nova" in text:
            self._last_hit = time.time()
            self.wake.Reset()
            return "wake"
        return None

    def _wake_worker(self):
        while True:
            chunk = self.wake_q.get()
            hit = self._spot(chunk)
            if hit == "wake" and not self.active:
                self.activate()
            elif hit == "stop":
                self.stop_speaking()

    def setup_hotkey(self):
        try:
            import keyboard
            if getattr(self, "_hk", None) is not None:
                try:
                    keyboard.remove_hotkey(self._hk)
                except Exception:
                    pass
            self._hk = keyboard.add_hotkey(self.cfg.get("hotkey", "ctrl+alt+n"), self._hotkey)
        except Exception:
            log.exception("hotkey")

    def _hotkey(self):
        if not self.active:
            self.show_window()
        self.toggle()

    def setup_tray(self):
        try:
            import pystray
            from PIL import Image

            def _quit(icon, item):
                icon.stop()
                os._exit(0)
            menu = pystray.Menu(
                pystray.MenuItem("Open Nova", lambda i, it: self.show_window(force=True), default=True),
                pystray.MenuItem("Talk now", lambda i, it: (self.show_window(), self.activate())),
                pystray.MenuItem("Pause listening", self._toggle_pause, checked=lambda it: self.paused),
                pystray.MenuItem("Quit Nova", _quit))
            self.tray = pystray.Icon("Nova", Image.open(APP_DIR / "ui" / "nova.png"), "NOVA — say “Nova”", menu)
            self.tray.run_detached()
        except Exception:
            log.exception("tray")

    def _toggle_pause(self, icon=None, item=None):
        self.paused = not self.paused

    def stop_speaking(self):
        """'Stop' heard by the listener: cut Nova off and stop any screen task."""
        if self.audio and self.audio.speaking:
            self.audio.clear()
            self.ui("state", {"state": "listening", "text": "Stopped. Listening..."})
        self.task_stop = True

    def _on_mic(self, chunk: bytes):
        if self.paused:
            return
        if not self.active or (self.audio and self.audio.speaking):
            try:                              # wake word / "stop" spotting happens off the audio thread
                self.wake_q.put_nowait(chunk)
            except queue.Full:
                pass
        if self.active and self.mic_q is not None:
            if self.audio and self.audio.speaking:
                return  # half-duplex: don't send Nova's own voice back
            self.loop.call_soon_threadsafe(self._put_mic, chunk)
            if chunk.count(0) < len(chunk) - 8:   # the voice gate is open = the user is talking
                self.last_activity = time.time()
            if time.time() - self._lvl_t > 0.08:
                self._lvl_t = time.time()
                a = np.frombuffer(chunk, dtype=np.int16)
                self.ui("level", {"mic": float(np.abs(a).mean()) / 2500})

    def _put_mic(self, chunk):
        if self.mic_q is not None:
            try:
                self.mic_q.put_nowait(chunk)
            except asyncio.QueueFull:
                pass

    # ---- public controls (any thread)
    def activate(self, text=None):
        if not self.cfg.get("api_key"):
            self.ui("need_key", {})
            return
        if self.active:
            if text:
                self._spawn(self._send_text(text))
            return
        self.active = True
        self.ui("chime", {})
        threading.Thread(target=self.show_window, daemon=True).start()
        self._spawn(self._run_session(text))

    def toggle(self):
        if self.active:
            if self.audio and self.audio.speaking:
                self.audio.clear()  # interrupt Nova
            else:
                self.deactivate()
        else:
            self.activate()

    def _deactivate_after_speech(self):
        time.sleep(1.5)
        for _ in range(40):
            if not (self.audio and self.audio.speaking):
                break
            time.sleep(0.25)
        self.deactivate()

    def deactivate(self):
        self.active = False
        self.sharing = False
        self.task_stop = True
        self.ui("sharing", {"on": False})
        if self.audio:
            self.audio.clear()

    async def _send_text(self, text):
        if self.session:
            self.last_activity = time.time()
            self.ui("transcript", {"role": "user", "text": text, "final": True})
            try:
                await self.session.send_realtime_input(text=text)
            except Exception:
                await self.session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)

    # ---- projects
    @property
    def project(self):
        pid = self.cfg.get("active_project")
        return P.find(pid) if pid else None

    def _silence_ms(self):
        p = self.project
        return P.PATIENCE.get(p.get("patience", "normal"), 900) if p else 600

    def _restart_session(self, intro):
        """System instructions changed (project on/off): reconnect with the new ones."""
        self.resume_handle = None
        if self.active:
            self.deactivate()
            def later():
                for _ in range(40):
                    if self.session is None:
                        break
                    time.sleep(0.1)
                time.sleep(0.3)
                self.activate(intro)
            threading.Thread(target=later, daemon=True).start()
        else:
            self.activate(intro)

    def set_project(self, pid, announce=True):
        p = P.find(pid) if pid else None
        self.cfg["active_project"] = p["id"] if p else ""
        save_config(self.cfg)
        self.ui("project", {"active": P.summary(p) if p else None})
        if announce:
            self._restart_session(f"(Project '{p['name']}' is now active. Greet me in one line, say where we are "
                                  f"(day {p.get('day', 1)}) and start.)" if p else "(Project closed. Back to normal Nova - say so in one line.)")
        return p

    def project_list(self):
        return {"projects": [P.summary(p) for p in P.all_projects()],
                "active": (self.project or {}).get("name")}

    def project_start(self, name):
        p = P.find(name)
        if not p:
            return {"status": "not_found", "projects": [x["name"] for x in P.all_projects()]}
        threading.Thread(target=self.set_project, args=(p["id"],), daemon=True).start()
        return {"status": "starting", "project": p["name"], "note": "Nova reconnects with the project's instructions in a moment."}

    def project_stop(self):
        threading.Thread(target=self.set_project, args=("",), daemon=True).start()
        return {"status": "stopping"}

    def project_save_progress(self, summary, day=None, next_step="", scores=None):
        p = self.project
        if not p:
            return {"status": "no_active_project"}
        r = P.log_session(p["id"], summary, day, scores, next_step)
        self.ui("project", {"active": P.summary(P.find(p["id"]))})
        return r

    def project_progress(self, name=""):
        p = P.find(name) if name else self.project
        return P.progress(p) if p else {"status": "not_found"}

    def project_resource(self, request, resource=""):
        p = self.project
        if not p:
            return {"status": "no_active_project"}
        return P.read_resource(p, request, resource, self.study)

    # ---- the Live session
    def _live_config(self, affective):
        kw = dict(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg["voice"]))),
            system_instruction=system_prompt(self.cfg) + (P.prompt_block(self.project) if self.project else ""),
            tools=[types.Tool(google_search=types.GoogleSearch()), types.Tool(function_declarations=DECLS)],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=200, silence_duration_ms=self._silence_ms())),
        )
        fast, aff = affective if isinstance(affective, tuple) else (False, affective)
        if fast:                                   # answer without hidden "thinking" = much quicker replies
            kw["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
        if aff:
            kw["enable_affective_dialog"] = True
        handle = self.resume_handle if time.time() - self.resume_time < 100 * 60 else None
        kw["session_resumption"] = types.SessionResumptionConfig(handle=handle)
        return types.LiveConnectConfig(**kw)

    async def _run_session(self, first_text=None):
        self.mic_q = asyncio.Queue(maxsize=200)
        self.state("connecting", "Connecting...")
        attempts = [(m, a) for m in self.cfg["live_models"] if m not in self.bad_models
                    for a in ([(True, True), (True, False), (False, True), (False, False)] if self.cfg.get("affective")
                              else [(True, False), (False, False)])]
        if not attempts:
            self.bad_models.clear()
            attempts = [(m, False) for m in self.cfg["live_models"]]
        reconnects = 0
        while True:
            last_err = None
            for model, affective in attempts:
                if not self.active:
                    break
                connected = False
                client = genai.Client(api_key=self.cfg["api_key"], http_options={"api_version": "v1alpha"})
                try:
                    async with client.aio.live.connect(model=model, config=self._live_config(affective)) as session:
                        connected = True
                        log.info("connected %s affective=%s", model, affective)
                        if self.cfg["live_models"][0] != model:
                            self.cfg["live_models"].remove(model)
                            self.cfg["live_models"].insert(0, model)
                            save_config(self.cfg)
                        self.session = session
                        self.last_activity = time.time()
                        self.state("listening", "Listening...")
                        if first_text:
                            await self._send_text(first_text)
                        tasks = [asyncio.create_task(c) for c in (self._sender(), self._receiver(),
                                                                   self._watchdog(), self._screen_sender())]
                        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for t in pending:          # stop the other workers of this (now ended) connection
                            t.cancel()
                        for t in done:
                            if not t.cancelled() and t.exception():
                                raise t.exception()
                except Exception as e:
                    msg = str(e)
                    log.warning("session %s affective=%s: %s", model, affective, msg)
                    if not connected:
                        last_err = msg
                        self.resume_handle = None      # an old handle may be the reason; try fresh
                        low = msg.lower()
                        if "quota" in low or "404" in low or "not found" in low:
                            self.bad_models.add(model)
                        if "api key" in low or "api_key" in low:
                            self.ui("error", {"text": "Your Gemini API key is not valid. Open Settings and paste a new key."})
                            last_err = None
                            self.active = False
                            break
                        continue
                finally:
                    self.session = None
                if connected:
                    last_err = None
                    break
            if last_err is None and self.active and reconnects < 6:
                # the server closed the conversation (it does this every few minutes): reconnect
                # quietly and keep the context (resumption handle + recent conversation)
                reconnects += 1
                first_text = None
                self.state("connecting", "Reconnecting...")
                await asyncio.sleep(0.3)
                continue
            break
        self.active = False
        self.mic_q = None
        if last_err:
            self.ui("error", {"text": "Couldn't connect to Gemini: " + last_err[:200]})
        self.state("standby", self._standby_text())

    async def _screen_sender(self):
        while self.active:
            await asyncio.sleep(2)
            if self.sharing and self.session:
                try:
                    jpg = await asyncio.to_thread(T.screenshot_jpeg)
                    await self.session.send_realtime_input(video=types.Blob(data=jpg, mime_type="image/jpeg"))
                    self.last_activity = time.time()
                except Exception:
                    log.exception("screen share")

    async def _sender(self):
        while self.active:
            try:
                chunk = await asyncio.wait_for(self.mic_q.get(), 0.5)
            except asyncio.TimeoutError:
                continue
            await self.session.send_realtime_input(audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))

    async def _watchdog(self):
        while self.active:
            await asyncio.sleep(1)
            busy = self.audio and self.audio.speaking
            if busy:
                self.last_activity = time.time()
                self.ui("level", {"out": self.audio.level})
            else:
                quiet = time.time() - self.last_activity
                st = self._last_state[0] if self._last_state else ""
                busy_task = st in ("working", "connecting", "thinking") and quiet < 90
                limit = float((self.project or {}).get("keep_listening") or self.cfg.get("active_seconds", 15))
                if quiet > limit and not busy_task:
                    self.active = False
        try:
            await self.session.close()
        except Exception:
            pass

    async def _receiver(self):
        user_buf, nova_buf = "", ""
        while self.active:
            async for msg in self.session.receive():
                if not self.active:
                    break
                if msg.data:
                    self.audio.play(msg.data)
                    if self._last_state and self._last_state[0] != "speaking":
                        self.state("speaking", "")
                sc = msg.server_content
                if sc:
                    if sc.input_transcription and sc.input_transcription.text:
                        user_buf += sc.input_transcription.text
                        self.last_activity = time.time()
                        self.ui("transcript", {"role": "user", "text": user_buf, "final": False})
                        self.state("thinking", "")
                    if sc.output_transcription and sc.output_transcription.text:
                        nova_buf += sc.output_transcription.text
                        self.ui("transcript", {"role": "nova", "text": nova_buf, "final": False})
                    if sc.grounding_metadata and sc.grounding_metadata.grounding_chunks:
                        src = [{"title": c.web.title, "uri": c.web.uri} for c in sc.grounding_metadata.grounding_chunks if c.web]
                        if src:
                            self.ui("sources", {"items": src})
                    if sc.interrupted:
                        self.audio.clear()
                    if sc.turn_complete:
                        if user_buf:
                            self._history("user", user_buf)
                            self.ui("transcript", {"role": "user", "text": user_buf, "final": True})
                        if nova_buf:
                            self._history("nova", nova_buf)
                            self.ui("transcript", {"role": "nova", "text": nova_buf, "final": True})
                        user_buf, nova_buf = "", ""
                        self.last_activity = time.time()
                        self.state("listening", "Listening...")
                if msg.tool_call:
                    await self._handle_tools(msg.tool_call)
                upd = getattr(msg, "session_resumption_update", None)
                if upd and getattr(upd, "resumable", False) and getattr(upd, "new_handle", None):
                    self.resume_handle, self.resume_time = upd.new_handle, time.time()
                if msg.go_away:
                    log.info("server go_away -> reconnecting")
                    raise ConnectionResetError("go_away")

    async def _handle_tools(self, tool_call):
        responses = []
        for fc in tool_call.function_calls:
            args = dict(fc.args or {})
            self.ui("tool", {"name": fc.name, "args": args})
            self.state("working", fc.name.replace("_", " "))
            if fc.name == "end_conversation":
                responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": "ok"}))
                threading.Thread(target=self._deactivate_after_speech, daemon=True).start()
                continue
            fn = self.tools.get(fc.name)
            try:
                result = await asyncio.wait_for(asyncio.to_thread(fn, **args), timeout=180) if fn else {"error": "unknown tool"}
            except Exception as e:
                log.exception("tool %s", fc.name)
                result = {"status": "error", "error": str(e)[:300]}
            if not isinstance(result, dict):
                result = {"result": result}
            brief = ", ".join(f"{k}={str(v)[:60]}" for k, v in args.items() if k != "content")
            self._history("tool", f"{fc.name}({brief}) -> {result.get('status', 'ok')} {str(result.get('error', result.get('note', '')))[:120]}")
            self.last_activity = time.time()
            responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
        await self.session.send_tool_response(function_responses=responses)


# ---------------------------------------------------------------- UI bridge
class Api:
    def __init__(self, engine: Engine):
        self._e = engine

    def activate(self):
        self._e.activate()

    def toggle(self):
        self._e.toggle()

    def send_text(self, text):
        if text.strip():
            self._e.activate(text.strip())

    # ---- projects (dashboard)
    def projects(self):
        return {"projects": [P.summary(p) for p in P.all_projects()], "active": (self._e.project or {}).get("id")}

    def project_get(self, pid):
        return P.find(pid)

    def project_save(self, data):
        p = P.save(data)
        if self._e.cfg.get("active_project") == p["id"]:
            self._e.ui("project", {"active": P.summary(p)})
        return p

    def project_delete(self, pid):
        if self._e.cfg.get("active_project") == pid:
            self._e.set_project("", announce=False)
        return P.delete(pid)

    def project_add_files(self, pid):
        paths = ask_paths("files", [("Documents", "*.pdf *.docx *.txt *.md")])
        return P.add_files(pid, paths) if paths else P.find(pid)

    def project_add_link(self, pid, url, title=""):
        return P.add_link(pid, url, title)

    def project_remove_resource(self, pid, index):
        return P.remove_resource(pid, index)

    def project_start(self, pid):
        threading.Thread(target=self._e.set_project, args=(pid,), daemon=True).start()
        return True

    def project_stop(self):
        threading.Thread(target=self._e.set_project, args=("",), daemon=True).start()
        return True

    def project_progress(self, pid):
        p = P.find(pid)
        return P.progress(p, 50) if p else None

    def get_settings(self):
        c = dict(self._e.cfg)
        c["has_key"] = bool(c.get("api_key"))
        c["has_notion"] = bool(c.get("notion_token"))
        c["notion_token"] = ""
        c["api_key"] = ""
        c["female"], c["male"] = FEMALE, MALE
        c["library_count"] = len(self._e.study.library()["files"])
        c["memories"] = T.load_memory()["facts"][-50:]
        c["wake_ready"] = self._e.wake is not None
        c["outputs"], c["inputs"] = Audio.devices()
        c["active_output"] = self._e.audio.out_name if self._e.audio else "none"
        c["active_input"] = self._e.audio.in_name if self._e.audio else "none"
        return c

    def test_speaker(self):
        if self._e.audio:
            self._e.audio.test_tone()
            return True
        return False

    def import_contacts(self):
        paths = ask_paths("file", [("Contacts", "*.vcf *.csv")])
        return T.import_contacts(paths[0]) if paths else None

    def share_toggle(self):
        if not self._e.active:
            self._e.activate("Please look at my screen.")
        return self._e.share_screen(not self._e.sharing)

    def stop_task(self):
        self._e.task_stop = True

    def save_settings(self, s):
        cfg = self._e.cfg
        if s.get("notion_token"):
            cfg["notion_token"] = s["notion_token"].strip()
            N.configure(cfg["notion_token"], cfg.get("notion_news_parent", ""))
        if s.get("api_key"):
            cfg["api_key"] = s["api_key"].strip()
            self._e._client = None
        for k in ("voice", "user_name", "hotkey", "mic_mode"):
            if s.get(k):
                cfg[k] = s[k]
        if s.get("active_seconds"):
            cfg["active_seconds"] = max(5, min(120, int(s["active_seconds"])))
        if "wake_word" in s:
            cfg["wake_word"] = bool(s["wake_word"])
        audio_changed = False
        for k in ("output_device", "input_device"):
            if k in s and s[k] != cfg.get(k, ""):
                cfg[k] = s[k]
                audio_changed = True
        save_config(cfg)
        if audio_changed and self._e.audio:
            done = threading.Event()

            def _re():
                try:
                    self._e.audio.reopen(cfg)
                except Exception as e:
                    self._e.ui("error", {"text": f"Audio device problem: {e}"})
                done.set()
            threading.Thread(target=_re, daemon=True).start()
            done.wait(6)
        self._e.setup_hotkey()
        self._e.init_wake()
        self._e.state("standby", self._e._standby_text())
        return self.get_settings()

    def forget_memory(self, text):
        T.forget(text)
        return self.get_settings()

    def add_files(self):
        total = None
        for p in ask_paths("files", [("Documents", "*.pdf *.docx *.txt *.md")]):
            total = self._e.study.add_to_library(p)
        return total

    def add_folder(self):
        paths = ask_paths("folder")
        return self._e.study.add_to_library(paths[0]) if paths else None

    def quiz_answer(self, choice):
        if self._e.active and self._e.session:
            self._e.activate(f"My answer is {choice}.")
        else:
            return self._e.study.answer_quiz(choice)

    def open_path(self, p):
        T.open_path(p)

    def open_url(self, u):
        T.open_url(u)


def ctypes_min(hwnd):
    try:
        import ctypes
        ctypes.windll.user32.ShowWindow(hwnd, 6)   # minimize Nova so it isn't in the way
    except Exception:
        pass


def ask_paths(kind, types_=None):
    """Native file/folder picker (runs in its own little Tk window, always on top)."""
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind == "folder":
            p = filedialog.askdirectory(parent=root)
            return [p] if p else []
        if kind == "file":
            p = filedialog.askopenfilename(parent=root, filetypes=types_ or [])
            return [p] if p else []
        return list(filedialog.askopenfilenames(parent=root, filetypes=types_ or []))
    finally:
        root.destroy()


UI_PORT, BRAIN_PORT, LISTENER_PORT = 47614, 47613, 47615


def tell_listener(cmd):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", LISTENER_PORT), timeout=1) as c:
            c.sendall((cmd + "\n").encode())
    except Exception:
        pass


def open_ui_window():
    """Open the interface as its own app window (Edge app mode). It runs in Edge's process,
    so the window never freezes even when Nova is busy."""
    import subprocess
    url = f"http://127.0.0.1:{UI_PORT}/"     # only called once Nova's server is up (engine.ready)
    profile = LOCAL / "ui-profile"
    for exe in (os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
                os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
                os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe")):
        if os.path.exists(exe):
            subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1200,780",
                              "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"])
            return
    import webbrowser
    webbrowser.open(url)


MIME = {".html": "text/html; charset=utf-8", ".png": "image/png", ".ico": "image/x-icon",
        ".js": "text/javascript", ".css": "text/css", ".json": "application/json"}


async def serve_ui(engine, api):
    from websockets.asyncio.server import serve
    from websockets.datastructures import Headers
    from websockets.http11 import Response
    ui_dir = (APP_DIR / "ui").resolve()

    def process_request(conn, req):
        path = req.path.split("?")[0]
        if path == "/ws":
            return None
        if path == "/":
            path = "/index.html"
        f = (ui_dir / path.lstrip("/")).resolve()
        if ui_dir not in f.parents or not f.is_file():
            return conn.respond(404, "not found")
        return Response(200, "OK", Headers([("Content-Type", MIME.get(f.suffix, "application/octet-stream")),
                                            ("Cache-Control", "no-store")]), f.read_bytes())

    async def handler(ws):
        engine.clients.add(ws)
        st = engine._last_state or ("standby", engine._standby_text())
        await ws.send(json.dumps({"t": "batch", "items": [["state", {"state": st[0], "text": st[1]}],
                                                          ["refresh", {}]]}, ensure_ascii=False))
        try:
            async for raw in ws:
                m = json.loads(raw)
                fn_name = m.get("fn", "")
                fn = getattr(api, fn_name, None)
                if m.get("t") != "call" or fn is None or fn_name.startswith("_"):
                    continue

                async def run(m=m, fn=fn):
                    try:
                        v = await asyncio.to_thread(fn, *m.get("args", []))
                    except Exception as e:
                        log.exception("api %s", m.get("fn"))
                        v = {"error": str(e)}
                    try:
                        await ws.send(json.dumps({"t": "ret", "id": m.get("id"), "v": v}, ensure_ascii=False, default=str))
                    except Exception:
                        pass
                asyncio.create_task(run())
        except Exception:
            pass
        finally:
            engine.clients.discard(ws)

    async with serve(handler, "127.0.0.1", UI_PORT, process_request=process_request, max_size=2 ** 24):
        if getattr(engine, "ready", None):
            engine.ready.set()
        engine._forever = asyncio.get_running_loop().create_future()
        await engine._forever


def loop_watchdog(engine):
    """If Nova's core loop ever freezes for 25 s, write what was stuck to the log and restart cleanly."""
    import faulthandler
    while True:
        time.sleep(10)
        fut = asyncio.run_coroutine_threadsafe(asyncio.sleep(0), engine.loop)
        try:
            fut.result(timeout=25)
        except Exception:
            with open(T.DATA_DIR / "nova.log", "a", encoding="utf-8") as f:
                f.write("\n=== FROZEN: thread dump ===\n")
                faulthandler.dump_traceback(file=f, all_threads=True)
            import subprocess
            pyw = Path(sys.executable).with_name("pythonw.exe")
            subprocess.Popen([str(pyw if pyw.exists() else sys.executable), str(APP_DIR / "nova.py")],
                             cwd=str(APP_DIR), creationflags=0x08000000)
            os._exit(3)


def main():
    import socket
    T._dpi_aware()
    first = next((a[2:] for a in sys.argv[1:] if a.startswith("--")), "background")
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", BRAIN_PORT))
        lock.listen(8)
    except OSError:          # already running: pass the command on
        try:
            with socket.create_connection(("127.0.0.1", BRAIN_PORT), timeout=2) as c:
                c.sendall((first + "\n").encode())
        except Exception:
            pass
        return
    (T.DATA_DIR / "nova.pid").write_text(str(os.getpid()))
    engine = Engine()
    api = Api(engine)
    engine.ready = threading.Event()
    engine.start()
    engine.api = api
    engine.ensure_ui_server()
    engine.ready.wait(10)
    threading.Thread(target=loop_watchdog, args=(engine,), daemon=True).start()

    def handle(cmd):
        if cmd == "activate":
            engine.show_window()
            engine.activate()
        elif cmd == "toggle":
            engine._hotkey()
        elif cmd == "open":
            engine.show_window(force=True)
        elif cmd == "stop":
            engine.stop_speaking()
        elif cmd == "quit":
            os._exit(0)

    if first != "background":
        threading.Thread(target=handle, args=(first,), daemon=True).start()
    while True:
        try:
            c, _ = lock.accept()
            c.settimeout(2)
            cmd = c.recv(256).decode(errors="ignore").strip()
            try:
                c.sendall(b"ok\n")
            except Exception:
                pass
            c.close()
            if cmd and cmd != "ping":
                threading.Thread(target=handle, args=(cmd,), daemon=True).start()
        except Exception:
            time.sleep(0.2)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.error(traceback.format_exc())
        raise
