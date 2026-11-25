"""Nova Projects: your own learning/working spaces (English speaking, vocabulary, math, international affairs...).

Each project has instructions (how Nova should behave), resources (PDFs, notes, links) and a progress log, so a
session always continues where the last one stopped.
"""
import json
import re
import time
import uuid
from pathlib import Path

import pc_tools as T

DIR = T.DATA_DIR / "projects"
DIR.mkdir(parents=True, exist_ok=True)
SEED = Path(__file__).resolve().parent / "projects_seed.json"
PATIENCE = {"quick": 500, "normal": 900, "patient": 1700}     # how long Nova waits after you stop talking (ms)


def _path(pid):
    return DIR / f"{pid}.json"


def _load(pid):
    try:
        return json.loads(_path(pid).read_text(encoding="utf-8"))
    except Exception:
        return None


def _write(p):
    p["updated"] = time.time()
    _path(p["id"]).write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def seed():
    """First run: add the starter projects (e.g. 'English with Nova')."""
    if any(DIR.glob("*.json")) or not SEED.exists():
        return
    try:
        for p in json.loads(SEED.read_text(encoding="utf-8")):
            p.setdefault("id", uuid.uuid4().hex[:10])
            p.setdefault("created", time.time())
            p.setdefault("resources", [])
            p.setdefault("sessions", [])
            p.setdefault("day", 1)
            _write(p)
    except Exception:
        pass


def all_projects():
    out = []
    for f in DIR.glob("*.json"):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return sorted(out, key=lambda p: -p.get("updated", 0))


def find(name_or_id):
    if not name_or_id:
        return None
    p = _load(name_or_id)
    if p:
        return p
    q = name_or_id.lower().strip()
    best, score = None, 0
    for p in all_projects():
        n = (p.get("name", "") + " " + p.get("subject", "")).lower()
        s = 100 if p.get("name", "").lower() == q else 70 if q in n else len(set(q.split()) & set(n.split())) * 20
        if s > score:
            best, score = p, s
    return best


def summary(p):
    last = (p.get("sessions") or [])[-1:] or [{}]
    return {"id": p["id"], "name": p.get("name"), "subject": p.get("subject", ""), "day": p.get("day", 1),
            "sessions": len(p.get("sessions") or []), "resources": len(p.get("resources") or []),
            "last": last[0].get("summary", ""), "last_time": last[0].get("t"), "patience": p.get("patience", "normal"),
            "keep_listening": p.get("keep_listening", 120)}


def save(data):
    p = _load(data.get("id", "")) if data.get("id") else None
    if not p:
        p = {"id": uuid.uuid4().hex[:10], "created": time.time(), "resources": [], "sessions": [], "day": 1}
    for k in ("name", "subject", "instructions", "patience"):
        if k in data and data[k] is not None:
            p[k] = str(data[k]).strip()
    for k in ("day", "keep_listening"):
        if data.get(k) not in (None, ""):
            p[k] = int(data[k])
    p["name"] = p.get("name") or "Untitled project"
    return _write(p)


def delete(pid):
    try:
        _path(pid).unlink()
        return True
    except Exception:
        return False


def add_files(pid, paths):
    p = _load(pid)
    if not p:
        return None
    have = {r.get("path") for r in p["resources"]}
    for x in paths:
        x = str(x)
        if x not in have and Path(x).exists():
            p["resources"].append({"type": "file", "path": x, "title": Path(x).name})
    return _write(p)


def add_link(pid, url, title=""):
    p = _load(pid)
    if not p or not url.strip():
        return None
    url = url.strip() if url.strip().startswith("http") else "https://" + url.strip()
    p["resources"].append({"type": "link", "url": url, "title": title.strip() or url})
    return _write(p)


def remove_resource(pid, index):
    p = _load(pid)
    if not p:
        return None
    try:
        p["resources"].pop(int(index))
    except Exception:
        pass
    return _write(p)


def log_session(pid, summary_text, day=None, scores=None, next_step=""):
    p = _load(pid)
    if not p:
        return {"status": "not_found"}
    if day:
        p["day"] = int(day)
    p.setdefault("sessions", []).append({"t": time.time(), "day": p.get("day", 1), "summary": summary_text.strip(),
                                         "scores": scores or {}, "next": next_step.strip()})
    p["sessions"] = p["sessions"][-200:]
    _write(p)
    return {"status": "saved", "day": p.get("day"), "sessions": len(p["sessions"])}


def progress(p, last=12):
    ss = p.get("sessions") or []
    return {"project": p.get("name"), "current_day": p.get("day", 1), "total_sessions": len(ss),
            "started": time.strftime("%d %b %Y", time.localtime(p.get("created", time.time()))),
            "history": [{"date": time.strftime("%d %b %Y %H:%M", time.localtime(s["t"])), "day": s.get("day"),
                         "summary": s.get("summary"), "scores": s.get("scores"), "next": s.get("next")} for s in ss[-last:]]}


def prompt_block(p):
    res = "\n".join(f"  {i + 1}. [{r['type']}] {r.get('title')}" + (f" - {r['url']}" if r.get("url") else "")
                    for i, r in enumerate(p.get("resources") or [])) or "  (none)"
    hist = "\n".join(f"  - {h['date']} (Day {h['day']}): {h['summary']}" + (f" | Next: {h['next']}" if h.get("next") else "")
                     for h in progress(p, 6)["history"]) or "  (no sessions yet - this is the first one)"
    return f"""

=== ACTIVE PROJECT: {p.get('name')} ({p.get('subject', '')}) ===
For this whole conversation, follow the project's instructions below. They take priority over your usual style
(but never over safety and honesty). Keep doing normal assistant tasks only if the user explicitly asks.

PROJECT INSTRUCTIONS (written by the user):
{p.get('instructions') or '(none)'}

CURRENT POSITION: Day {p.get('day', 1)} · {len(p.get('sessions') or [])} sessions so far.
RECENT SESSIONS:
{hist}

RESOURCES the user added (use project_resource to read/quiz from them):
{res}

PROJECT RULES:
- Continue exactly from the current position; never restart the program unless the user asks.
- Let the user finish speaking; if they pause mid-thought, wait or encourage them to continue.
- Before the session ends (user says stop/bye/that's all, or a day's practice is finished), call project_save_progress
  with a 2-3 line summary of what was practised, mistakes to work on, scores if relevant, and where to start next time.
  Move to the next day only when the day's goals are done.
- If the user asks about progress, call project_progress and report it clearly (day, what's done, what's next).
=== END PROJECT ==="""


def read_resource(p, question, which, study):
    """Answer a question / build practice from a project resource (PDF, doc, link)."""
    rs = p.get("resources") or []
    if not rs:
        return {"status": "no_resources", "note": "This project has no files or links yet."}
    pick = []
    if which:
        w = which.lower().strip()
        if re.fullmatch(r"\d+", w) and 0 < int(w) <= len(rs):
            pick = [rs[int(w) - 1]]
        else:
            pick = [r for r in rs if w in (r.get("title", "") + r.get("url", "") + r.get("path", "")).lower()]
    pick = pick or rs[:3]
    parts, used = [], []
    for r in pick[:3]:
        try:
            if r["type"] == "file":
                parts.append(study._upload(Path(r["path"])))
            else:
                page = T.read_webpage(r["url"])
                txt = page.get("text") if isinstance(page, dict) else str(page)
                parts.append(f"[{r.get('title')}] {r['url']}\n{(txt or '')[:20000]}")
            used.append(r.get("title"))
        except Exception as e:
            used.append(f"{r.get('title')} (could not read: {str(e)[:80]})")
    prompt = (f"You are helping with the learning project '{p.get('name')}'. Using ONLY the attached resources, "
              f"answer or prepare: {question}\nKeep it concise and practical; quote exact words/definitions where useful.")
    ans = study._generate(parts + [prompt])
    return {"answer": (ans or "")[:5000], "used": used}
