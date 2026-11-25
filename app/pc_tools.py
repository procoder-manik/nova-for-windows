"""PC control tools for Nova: apps, browser, files, drives, volume, memory."""
import ctypes
import datetime as dt
import json
import os
import shutil
import string
import subprocess
import time
import urllib.parse
import webbrowser
from pathlib import Path

DATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "Nova"
DATA_DIR.mkdir(parents=True, exist_ok=True)
MEMORY_FILE = DATA_DIR / "memory.json"
NOTES_DIR = Path.home() / "Documents" / "Nova Notes"

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".py", ".js", ".ts", ".html", ".css", ".xml",
            ".log", ".ini", ".yaml", ".yml", ".php", ".sql", ".java", ".c", ".cpp", ".bat", ".ps1"}
SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "appdata",
             "$recycle.bin", "system volume information", "node_modules", ".git", "venv",
             ".venv", "__pycache__", "windows.old", "$windows.~bt"}

# pending confirmations: key -> timestamp (a risky action must be asked first)
_pending: dict[str, float] = {}


def _need_confirm(key: str, confirmed: bool, question: str):
    """Returns a dict asking for confirmation, or None if confirmed properly."""
    now = time.time()
    if confirmed and key in _pending and now - _pending[key] < 180:
        _pending.pop(key, None)
        return None
    _pending[key] = now
    return {"status": "needs_confirmation",
            "ask_user": question,
            "note": "Ask the user this out loud. Only if they clearly say yes, call the same tool again with confirmed=true."}


# ---------------------------------------------------------------- apps / web
APP_ALIASES = {
    "chrome": "chrome", "google chrome": "chrome", "ক্রোম": "chrome", "গুগল ক্রোম": "chrome",
    "edge": "msedge", "microsoft edge": "msedge", "brave": "brave",
    "notepad": "notepad", "নোটপ্যাড": "notepad", "calculator": "calc", "ক্যালকুলেটর": "calc",
    "file explorer": "explorer", "explorer": "explorer", "this pc": "explorer",
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "settings": "ms-settings:", "সেটিংস": "ms-settings:", "task manager": "taskmgr",
    "paint": "mspaint", "cmd": "cmd", "command prompt": "cmd", "powershell": "powershell",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "camera": "microsoft.windows.camera:", "store": "ms-windows-store:",
}


def _start_menu_shortcuts():
    roots = [Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
             Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
             Path.home() / "Desktop"]
    for r in roots:
        if r.exists():
            for p in r.rglob("*.lnk"):
                yield p


_APPS: list = []          # [(name, app_id)] from Get-StartApps (covers Store apps too)


def warm_app_index():
    """Build the list of every app in the Start menu once, in the background."""
    global _APPS
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-StartApps | ForEach-Object { $_.Name + '|' + $_.AppID }"],
                             capture_output=True, text=True, timeout=30, creationflags=0x08000000).stdout
        _APPS = [tuple(l.split("|", 1)) for l in out.splitlines() if "|" in l]
    except Exception:
        _APPS = []


def _best_app(key: str):
    if not _APPS:
        warm_app_index()
    best = None
    for name, aid in _APPS:
        n = name.lower()
        if n == key:
            return name, aid
        if key in n and (best is None or len(n) < len(best[0])):
            best = (name, aid)
    if best is None:
        words = [w for w in key.split() if len(w) > 2]
        for name, aid in _APPS:
            if words and all(w in name.lower() for w in words):
                return name, aid
    return best


def open_app(name: str):
    key = name.strip().lower()
    target = APP_ALIASES.get(key)
    try:
        if target:
            if target.endswith(":"):
                os.startfile(target)
            else:
                subprocess.Popen(f'start "" {target}', shell=True, creationflags=0x08000000)
            return {"status": "opened", "app": name}
        hit = _best_app(key)
        if hit:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{hit[1]}"])
            return {"status": "opened", "app": hit[0]}
        for lnk in _start_menu_shortcuts():
            if key in lnk.stem.lower():
                os.startfile(str(lnk))
                return {"status": "opened", "app": lnk.stem}
        return {"status": "not_found", "note": f"No installed app called '{name}'. Ask the user for the exact name, or offer to open its website."}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def close_app(name: str, confirmed: bool = False):
    proc = APP_ALIASES.get(name.strip().lower(), name.strip())
    if not proc.lower().endswith(".exe"):
        proc += ".exe"
    ask = _need_confirm("close:" + proc.lower(), confirmed,
                        f"Close {name}? Unsaved work in it may be lost.")
    if ask:
        return ask
    r = subprocess.run(["taskkill", "/IM", proc, "/F"], capture_output=True, text=True)
    return {"status": "closed" if r.returncode == 0 else "not_running", "detail": (r.stdout or r.stderr).strip()[:200]}


def _chrome_path():
    for p in [os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
              os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
              os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe")]:
        if os.path.exists(p):
            return p
    return None


def open_url(url: str):
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    chrome = _chrome_path()
    if chrome:
        subprocess.Popen([chrome, url])
    else:
        webbrowser.open(url)
    return {"status": "opened", "url": url}


def search_in_browser(query: str, site: str = ""):
    q = f"site:{site} {query}" if site else query
    return open_url("https://www.google.com/search?q=" + urllib.parse.quote(q))


def youtube_search(query: str):
    return open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))


def media_control(action: str, steps: int = 5):
    import keyboard
    keys = {"volume_up": "volume up", "volume_down": "volume down", "mute": "volume mute",
            "play_pause": "play/pause media", "next": "next track", "previous": "previous track"}
    k = keys.get(action)
    if not k:
        return {"status": "error", "error": "unknown action"}
    for _ in range(max(1, min(int(steps), 25)) if action.startswith("volume_") else 1):
        keyboard.send(k)
    return {"status": "done", "action": action}


# ---------------------------------------------------------------- drives / files
def list_drives():
    kinds = {2: "removable (pen drive / card)", 3: "local disk", 4: "network", 5: "CD/DVD", 6: "RAM disk"}
    out = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if os.path.exists(root):
            t = ctypes.windll.kernel32.GetDriveTypeW(root)
            item = {"drive": root, "type": kinds.get(t, "unknown")}
            try:
                u = shutil.disk_usage(root)
                item.update(total_gb=round(u.total / 1e9, 1), free_gb=round(u.free / 1e9, 1))
            except Exception:
                pass
            out.append(item)
    return {"drives": out}


def _resolve(path: str) -> Path:
    p = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    shortcuts = {"desktop": Path.home() / "Desktop", "downloads": Path.home() / "Downloads",
                 "documents": Path.home() / "Documents", "pictures": Path.home() / "Pictures",
                 "videos": Path.home() / "Videos", "music": Path.home() / "Music", "home": Path.home()}
    return shortcuts.get(p.lower(), Path(p))


def list_folder(path: str):
    p = _resolve(path)
    if not p.exists():
        return {"status": "error", "error": f"{p} not found"}
    items = []
    try:
        for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:300]:
            try:
                items.append({"name": e.name, "type": "folder" if e.is_dir() else "file",
                              "size_kb": None if e.is_dir() else round(e.stat().st_size / 1024)})
            except Exception:
                pass
    except PermissionError:
        return {"status": "error", "error": "permission denied"}
    return {"path": str(p), "count": len(items), "items": items}


def search_files(name_contains: str, folder: str = "", extension: str = ""):
    roots = [_resolve(folder)] if folder else [Path.home() / d for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos")]
    if not folder:
        for d in list_drives()["drives"]:
            if not d["drive"].upper().startswith("C"):
                roots.append(Path(d["drive"]))
    needle = name_contains.lower()
    ext = extension.lower().lstrip(".")
    found, deadline = [], time.time() + 20
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for f in filenames:
                fl = f.lower()
                if needle in fl and (not ext or fl.endswith("." + ext)):
                    found.append(os.path.join(dirpath, f))
                    if len(found) >= 40:
                        return {"results": found, "note": "first 40 matches"}
            if time.time() > deadline:
                return {"results": found, "note": "search stopped after 20 seconds"}
    return {"results": found}


def read_document_text(p: Path, max_chars: int = 60000) -> str:
    ext = p.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        r = PdfReader(str(p))
        parts = []
        for page in r.pages:
            parts.append(page.extract_text() or "")
            if sum(map(len, parts)) > max_chars:
                break
        return "\n".join(parts)[:max_chars]
    if ext == ".docx":
        import docx
        return "\n".join(par.text for par in docx.Document(str(p)).paragraphs)[:max_chars]
    if ext in TEXT_EXT or ext == "":
        return p.read_text(encoding="utf-8", errors="replace")[:max_chars]
    raise ValueError(f"Can't read {ext} files as text")


def read_file(path: str):
    p = _resolve(path)
    if not p.exists():
        return {"status": "error", "error": f"{p} not found"}
    try:
        text = read_document_text(p, 20000)
    except Exception as e:
        return {"status": "error", "error": str(e)}
    if p.suffix.lower() == ".pdf" and len(text.strip()) < 50:
        return {"status": "scanned_pdf", "note": "This PDF has no text layer (scanned). Use study_ask with this file to let Nova read it with vision."}
    return {"path": str(p), "chars": len(text), "content": text}


def open_path(path: str):
    p = _resolve(path)
    if not p.exists():
        return {"status": "error", "error": f"{p} not found"}
    os.startfile(str(p))
    return {"status": "opened", "path": str(p)}


def create_folder(path: str):
    p = _resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return {"status": "created", "path": str(p)}


def write_file(path: str, content: str, overwrite: bool = False, confirmed: bool = False):
    p = _resolve(path)
    if p.exists():
        if not overwrite:
            return {"status": "exists", "note": "File already exists. Ask the user if it should be replaced; if yes call with overwrite=true."}
        ask = _need_confirm("write:" + str(p).lower(), confirmed, f"Replace the existing file {p.name}?")
        if ask:
            return ask
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"status": "saved", "path": str(p)}


def delete_path(path: str, confirmed: bool = False):
    p = _resolve(path)
    if not p.exists():
        return {"status": "error", "error": f"{p} not found"}
    ask = _need_confirm("delete:" + str(p).lower(), confirmed,
                        f"Move '{p.name}' to the Recycle Bin?")
    if ask:
        return ask
    from send2trash import send2trash
    send2trash(str(p))
    return {"status": "moved_to_recycle_bin", "path": str(p)}


def get_datetime():
    now = dt.datetime.now()
    return {"now": now.strftime("%A, %d %B %Y, %I:%M %p"), "timezone": "Asia/Dhaka (local PC time)"}


def system_status():
    class SPS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte), ("Reserved1", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
    s = SPS()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
    u = shutil.disk_usage("C:\\")
    return {"battery_percent": s.BatteryLifePercent if s.BatteryLifePercent != 255 else None,
            "charging": s.ACLineStatus == 1, "c_drive_free_gb": round(u.free / 1e9, 1)}


# ---------------------------------------------------------------- memory
def load_memory():
    try:
        return json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"facts": []}


def _save_memory(m):
    MEMORY_FILE.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def remember(fact: str, category: str = "general"):
    m = load_memory()
    m["facts"] = [f for f in m["facts"] if f["fact"].strip().lower() != fact.strip().lower()]
    m["facts"].append({"fact": fact.strip(), "category": category, "date": dt.date.today().isoformat()})
    m["facts"] = m["facts"][-300:]
    _save_memory(m)
    return {"status": "remembered", "total": len(m["facts"])}


def forget(text: str):
    m = load_memory()
    before = len(m["facts"])
    m["facts"] = [f for f in m["facts"] if text.lower() not in f["fact"].lower()]
    _save_memory(m)
    return {"status": "forgotten", "removed": before - len(m["facts"])}


def memory_prompt() -> str:
    facts = load_memory()["facts"]
    if not facts:
        return "(nothing yet)"
    return "\n".join(f"- [{f['category']}] {f['fact']}" for f in facts[-150:])


# ---------------------------------------------------------------- windows & screen
def _user32():
    return ctypes.windll.user32


def find_window(title_contains: str, exact: bool = False):
    """Return (hwnd, title) of the first visible window whose title contains (or equals) the text."""
    u = _user32()
    found = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        if u.IsWindowVisible(hwnd):
            n = u.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value.strip().lower()
                if (t == title_contains.lower()) if exact else (title_contains.lower() in t):
                    found.append((hwnd, buf.value))
        return True
    u.EnumWindows(EnumProc(cb), 0)
    return found[0] if found else (None, None)


def focus_window(hwnd):
    u = _user32()
    u.ShowWindow(hwnd, 9)            # SW_RESTORE
    try:
        import keyboard
        keyboard.press_and_release("alt")   # lets SetForegroundWindow work
    except Exception:
        pass
    u.SetForegroundWindow(hwnd)
    time.sleep(0.8)


def screenshot_png(hwnd=None) -> bytes:
    import io
    from PIL import ImageGrab
    bbox = None
    if hwnd:
        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
        r = RECT()
        _user32().GetWindowRect(hwnd, ctypes.byref(r))
        bbox = (max(r.l, 0), max(r.t, 0), r.r, r.b)
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    img.thumbnail((1920, 1920))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


APP_WINDOW_TITLES = {"whatsapp": "WhatsApp", "chrome": "Chrome", "gmail": "Gmail", "telegram": "Telegram",
                     "phone link": "Phone Link", "outlook": "Outlook", "messenger": "Messenger"}


# ---------------------------------------------------------------- contacts & calls
CONTACTS_FILE = DATA_DIR / "contacts.json"


def _norm_num(n: str) -> str:
    d = "".join(ch for ch in n if ch.isdigit() or ch == "+")
    if d.startswith("01") and len(d) == 11:
        d = "+88" + d
    elif d.startswith("8801"):
        d = "+" + d
    return d


def _phone_link_contacts():
    """Read contacts synced by Windows Phone Link (read-only copy of its database)."""
    import glob
    import sqlite3
    import tempfile
    out = []
    base = os.path.expandvars(r"%LOCALAPPDATA%\Packages\Microsoft.YourPhone_8wekyb3d8bbwe\LocalCache\Indexed")
    for db in glob.glob(base + r"\*\System\Database\contacts.db"):
        tmp = Path(tempfile.gettempdir()) / "nova_contacts.db"
        try:
            shutil.copy2(db, tmp)
            con = sqlite3.connect(str(tmp))
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            cols = {t: [c[1] for c in con.execute(f"pragma table_info('{t}')")] for t in tables}
            name_t = next((t for t in tables if "display_name" in cols[t]), None)
            num_t = next((t for t in tables if "phone_number" in cols[t]), None)
            if name_t and num_t:
                key = "contact_id" if "contact_id" in cols[num_t] else None
                if key and key in cols[name_t]:
                    q = f"select n.display_name, p.phone_number from '{name_t}' n join '{num_t}' p on n.contact_id=p.contact_id"
                    for name, num in con.execute(q):
                        if name and num:
                            out.append({"name": name, "number": _norm_num(num), "source": "Phone Link"})
            con.close()
        except Exception:
            pass
    return out


def _saved_contacts():
    try:
        return json.loads(CONTACTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def import_contacts(path: str):
    """Import a .vcf (phone/Google Contacts export) or .csv (Google Contacts CSV)."""
    p = _resolve(path)
    if not p.exists():
        return {"status": "error", "error": f"{p} not found"}
    items = []
    text = p.read_text(encoding="utf-8", errors="replace")
    if p.suffix.lower() == ".vcf":
        for card in text.split("BEGIN:VCARD"):
            name = next((l.split(":", 1)[1] for l in card.splitlines() if l.upper().startswith(("FN:", "FN;"))), "")
            for l in card.splitlines():
                if l.upper().startswith("TEL") and ":" in l:
                    items.append({"name": name.strip(), "number": _norm_num(l.split(":", 1)[1]), "source": "import"})
    else:
        import csv
        for row in csv.DictReader(text.splitlines()):
            name = row.get("Name") or " ".join(x for x in [row.get("First Name"), row.get("Last Name")] if x)
            for k, v in row.items():
                if k and "Phone" in k and "Value" in k and v:
                    for n in v.split(":::"):
                        items.append({"name": (name or "").strip(), "number": _norm_num(n), "source": "import"})
    items = [i for i in items if i["name"] and len(i["number"]) >= 6]
    CONTACTS_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"status": "imported", "contacts": len(items)}


def find_contact(name: str):
    allc = _saved_contacts() + _phone_link_contacts()
    q = name.strip().lower()
    hits = [c for c in allc if q in c["name"].lower()]
    if not hits:
        words = [w for w in q.split() if len(w) > 1]
        hits = [c for c in allc if any(w in c["name"].lower() for w in words)]
    seen, uniq = set(), []
    for h in hits:
        if h["number"] not in seen:
            seen.add(h["number"])
            uniq.append(h)
    if not allc:
        return {"status": "no_contacts", "note": "No contacts available. Ask the user to link their phone in Phone Link (with contacts permission) or import a contacts file (.vcf/.csv) from Settings."}
    return {"matches": uniq[:8]}


def make_call(name_or_number: str):
    n = name_or_number.strip()
    digits = "".join(ch for ch in n if ch.isdigit())
    if len(digits) >= 6:
        number, who = _norm_num(n), n
    else:
        m = find_contact(n).get("matches") or []
        if not m:
            return {"status": "not_found", "note": f"No contact named {n}."}
        if len(m) > 1 and len({x["name"] for x in m}) > 1:
            return {"status": "multiple", "matches": m, "note": "Ask the user which one, then call make_call with the number."}
        number, who = m[0]["number"], m[0]["name"]
    os.startfile("tel:" + number)          # handled by Phone Link when the phone is linked
    return {"status": "dialing", "to": who, "number": number,
            "note": "Phone Link opened the call. If it shows a Call button, the user may need to press it once."}


def whatsapp_send(name_or_number: str, message: str, confirmed: bool = False):
    n = name_or_number.strip()
    digits = "".join(ch for ch in n if ch.isdigit())
    if len(digits) >= 6:
        number, who = _norm_num(n), n
    else:
        m = find_contact(n).get("matches") or []
        if not m:
            return {"status": "not_found", "note": f"No contact named {n}."}
        number, who = m[0]["number"], m[0]["name"]
    ask = _need_confirm(f"wa:{number}:{message}", confirmed, f"Send WhatsApp to {who}: \"{message}\"?")
    if ask:
        return ask
    os.startfile(f"whatsapp://send?phone={number.lstrip('+')}&text={urllib.parse.quote(message)}")
    time.sleep(4)
    hwnd, _ = find_window("WhatsApp")
    if hwnd:
        focus_window(hwnd)
        import keyboard
        keyboard.send("enter")
        return {"status": "sent", "to": who}
    return {"status": "opened", "note": "WhatsApp opened with the message typed; press Enter to send."}


# ---------------------------------------------------------------- web pages
def read_webpage(url: str, show_in_browser: bool = True):
    import urllib.request
    from html.parser import HTMLParser
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if show_in_browser:
        open_url(url)

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.skip = 0
            self.text, self.links, self._a, self._h = [], [], None, None

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "noscript", "svg", "nav", "footer"):
                self.skip += 1
            if tag == "a":
                self._a = [dict(attrs).get("href", ""), ""]
            if tag in ("h1", "h2", "h3"):
                self._h = ""

        def handle_endtag(self, tag):
            if tag in ("script", "style", "noscript", "svg", "nav", "footer") and self.skip:
                self.skip -= 1
            if tag == "a" and self._a:
                t = " ".join(self._a[1].split())
                if len(t) > 25 and self._a[0]:
                    self.links.append((t, urllib.parse.urljoin(url, self._a[0])))
                self._a = None
            if tag in ("h1", "h2", "h3") and self._h is not None:
                self._h = None

        def handle_data(self, d):
            if self.skip:
                return
            if self._a is not None:
                self._a[1] += d
            if d.strip():
                self.text.append(d.strip())

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130 Safari/537.36",
                                               "Accept-Language": "bn,en;q=0.8"})
    try:
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="replace")
    except Exception as e:
        return {"status": "error", "error": str(e)[:200], "note": "Page couldn't be fetched; use Google Search instead."}
    p = P()
    p.feed(html)
    seen, heads = set(), []
    for t, l in p.links:
        if t not in seen:
            seen.add(t)
            heads.append({"title": t[:160], "url": l})
    return {"url": url, "headlines": heads[:30], "text": " ".join(p.text)[:9000]}


# ---------------------------------------------------------------- screen control
def _dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def screenshot_jpeg() -> bytes:
    import io
    from PIL import ImageGrab
    img = ImageGrab.grab()
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=70)
    return buf.getvalue()


def screenshot_for_control():
    """Primary-screen PNG scaled to max 1366 px wide; returns (png, scale)."""
    import io
    from PIL import ImageGrab
    img = ImageGrab.grab()
    scale = min(1.0, 1366 / img.width)
    if scale < 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue(), scale


def mouse_click(x: int, y: int, double: bool = False):
    u = _user32()
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for _ in range(2 if double else 1):
        u.mouse_event(0x0002, 0, 0, 0, 0)
        u.mouse_event(0x0004, 0, 0, 0, 0)
        time.sleep(0.08)


def mouse_scroll(x: int, y: int, notches: int):
    u = _user32()
    u.SetCursorPos(int(x), int(y))
    u.mouse_event(0x0800, 0, 0, int(notches) * 120, 0)

