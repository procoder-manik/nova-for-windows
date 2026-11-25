"""Study + mentor features: PDF library, Q&A, notes, MCQ quizzes, past-question analysis, progress."""
import datetime as dt
import json
import os
import re
import time
from pathlib import Path

from google.genai import types

from pc_tools import DATA_DIR, NOTES_DIR, _resolve, read_document_text

LIB_FILE = DATA_DIR / "library.json"
UPLOADS_FILE = DATA_DIR / "uploads.json"
PROGRESS_FILE = DATA_DIR / "progress.json"
DOC_EXT = {".pdf", ".docx", ".txt", ".md"}


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _save(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _json_from_text(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = min([i for i in (text.find("["), text.find("{")) if i >= 0] or [0])
    return json.loads(text[start:])


class Study:
    def __init__(self, client_getter, text_models, ui):
        self._client = client_getter
        self.models = text_models
        self.ui = ui              # callable(event: str, data: dict)
        self.quiz = None          # {"title", "questions": [...], "i", "score", "wrong": []}
        self._cool: dict = {}

    # ------------------------------------------------------------ model calls
    def _generate(self, contents, config=None):
        """Try models in order; a model that is busy/over quota is skipped for 10 minutes."""
        last = None
        now = time.time()
        order = [m for m in self.models if self._cool.get(m, 0) < now] or list(self.models)
        for m in order:
            try:
                r = self._client().models.generate_content(model=m, contents=contents, config=config)
                if self.models[0] != m:                 # remember the model that works
                    self.models.remove(m)
                    self.models.insert(0, m)
                return r.text or ""
            except Exception as e:
                last = e
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    time.sleep(6)                    # free-tier rate limit: wait a moment and retry once
                    try:
                        r = self._client().models.generate_content(model=m, contents=contents, config=config)
                        return r.text or ""
                    except Exception as e2:
                        last = e2
                self._cool[m] = time.time() + (86400 if "404" in str(last) else 300)
                continue
        raise RuntimeError(f"All study models failed: {last}")

    def _upload(self, path: Path):
        cache = _load(UPLOADS_FILE, {})
        key = str(path).lower()
        mtime = path.stat().st_mtime
        c = cache.get(key)
        if c and c["mtime"] == mtime and c["expires"] > time.time():
            return types.Part.from_uri(file_uri=c["uri"], mime_type=c["mime"])
        mime = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/plain"}.get(path.suffix.lower())
        if mime is None:  # docx etc -> send extracted text
            return types.Part.from_text(text=f"[{path.name}]\n" + read_document_text(path, 200000))
        f = self._client().files.upload(file=str(path), config={"mime_type": mime, "display_name": path.name[:100]})
        for _ in range(60):
            if str(getattr(f, "state", "ACTIVE")).endswith("ACTIVE"):
                break
            time.sleep(2)
            f = self._client().files.get(name=f.name)
        cache[key] = {"uri": f.uri, "mime": mime, "mtime": mtime, "expires": time.time() + 46 * 3600}
        _save(UPLOADS_FILE, cache)
        return types.Part.from_uri(file_uri=f.uri, mime_type=mime)

    # ------------------------------------------------------------ library
    def library(self):
        return _load(LIB_FILE, {"files": []})

    def add_to_library(self, path: str, tag: str = ""):
        p = _resolve(path)
        if not p.exists():
            return {"status": "error", "error": f"{p} not found"}
        lib = self.library()
        known = {f["path"].lower() for f in lib["files"]}
        paths = [p] if p.is_file() else [x for x in p.rglob("*") if x.suffix.lower() in DOC_EXT]
        added = 0
        for x in paths:
            if str(x).lower() not in known and x.suffix.lower() in DOC_EXT:
                lib["files"].append({"path": str(x), "name": x.name, "tag": tag or x.parent.name,
                                     "size_mb": round(x.stat().st_size / 1e6, 1)})
                added += 1
        _save(LIB_FILE, lib)
        self.ui("library", {"count": len(lib["files"])})
        return {"status": "added", "new_files": added, "library_total": len(lib["files"])}

    def list_library(self, contains: str = ""):
        files = self.library()["files"]
        if contains:
            c = contains.lower()
            files = [f for f in files if c in f["name"].lower() or c in f["tag"].lower()]
        return {"count": len(files), "files": [f"{f['name']}  (folder: {f['tag']}, {f['size_mb']} MB)" for f in files[:120]]}

    def _pick(self, hint: str, question: str, limit: int = 3):
        files = self.library()["files"]
        if not files:
            return []
        if hint:
            words = [w for w in re.split(r"\W+", hint.lower()) if len(w) > 1]
            scored = sorted(((sum(w in (f["name"] + " " + f["tag"]).lower() for w in words), f) for f in files),
                            key=lambda t: -t[0])
            hits = [f for s, f in scored if s > 0]
            if hits:
                return [Path(f["path"]) for f in hits[:limit]]
        names = "\n".join(f"{i}: {f['name']} (folder {f['tag']})" for i, f in enumerate(files[:400]))
        try:
            txt = self._generate(f"Pick up to {limit} file numbers most likely to answer: {question or hint}\n"
                                 f"Files:\n{names}\nReply only with JSON list of numbers, e.g. [2,5]. If none fit, reply [].")
            idx = _json_from_text(txt)
            return [Path(files[i]["path"]) for i in idx if 0 <= i < len(files)][:limit]
        except Exception:
            return []

    # ------------------------------------------------------------ Q&A / notes
    def study_ask(self, question: str, file_hint: str = ""):
        files = self._pick(file_hint, question)
        parts = [self._upload(p) for p in files]
        prompt = ("You are a careful tutor for Bangladeshi job exams (BCS, bank, govt). Answer the question "
                  "using the attached documents. Mention which document and page the answer comes from. "
                  "If the documents don't contain it, say so and answer from general knowledge, clearly marked. "
                  "Reply in the same language as the question (Bangla or English), concise, spoken-style.\n\n"
                  f"Question: {question}")
        if not parts:
            prompt += "\n(No matching documents in the library.)"
        ans = self._generate(parts + [prompt])
        return {"answer": ans[:4000], "used_files": [p.name for p in files]}

    def summarize(self, file_hint: str, focus: str = "", language: str = "Bangla"):
        files = self._pick(file_hint, focus or file_hint, limit=1)
        if not files:
            return {"status": "error", "error": "No matching file in the library. Ask the user to add it first (add_to_library)."}
        p = files[0]
        prompt = (f"Make clear study notes in {language} from this document"
                  f"{' focusing on ' + focus if focus else ''}. Structure: key points with headings, important facts, "
                  "dates, numbers and definitions to memorize, likely exam questions, and a 5-line quick revision. "
                  "Use Markdown.")
        notes = self._generate([self._upload(p), prompt])
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        out = NOTES_DIR / f"{p.stem} - notes{(' - ' + focus) if focus else ''}.md"
        out = out.with_name(re.sub(r'[<>:"/\\|?*]', "_", out.name))
        out.write_text(f"# {p.stem}\n\n" + notes, encoding="utf-8")
        self.ui("notes", {"path": str(out), "title": p.stem, "text": notes[:20000]})
        return {"status": "saved", "notes_file": str(out), "preview": notes[:1500]}

    # ------------------------------------------------------------ quizzes
    def make_quiz(self, topic: str = "", file_hint: str = "", count: int = 10, exam: str = "",
                  year: str = "", difficulty: str = "exam level", language: str = "Bangla"):
        count = max(3, min(int(count or 10), 30))
        files = self._pick(file_hint, topic or exam) if (file_hint or not exam) else []
        spec = (f"Create {count} multiple-choice questions in {language}. Topic: {topic or 'mixed'}. "
                f"{('Exam: ' + exam + '. ') if exam else ''}{('Year: ' + str(year) + '. ') if year else ''}"
                f"Difficulty: {difficulty}. Each question has exactly 4 options A-D and one correct answer, "
                "plus a one-line explanation and a short topic label. ")
        if exam and not files:
            spec += ("Use real previous-year questions from that exam (and year if given) where you can find them, "
                     "otherwise write questions in the same style. ")
        spec += ('Return ONLY JSON: [{"q": "...", "options": {"A": "...", "B": "...", "C": "...", "D": "..."}, '
                 '"answer": "A", "explain": "...", "topic": "..."}]')
        parts = [self._upload(p) for p in files]
        cfg = None if parts else types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
        qs = _json_from_text(self._generate(parts + [spec], cfg))
        qs = [q for q in qs if q.get("q") and q.get("options") and q.get("answer")][:count]
        if not qs:
            return {"status": "error", "error": "Could not create questions."}
        title = " / ".join(x for x in [exam, str(year) if year else "", topic, files[0].stem if files else ""] if x) or "Quiz"
        self.quiz = {"title": title, "questions": qs, "i": 0, "score": 0, "wrong": []}
        self.ui("quiz", self._quiz_view())
        return {"status": "started", "title": title, "total": len(qs), "question_1": self._q_text(0),
                "instructions": "Read question 1 with its options aloud. Wait for the user's answer, then call answer_quiz."}

    def _q_text(self, i):
        q = self.quiz["questions"][i]
        return f"Q{i + 1}. {q['q']}  " + "  ".join(f"{k}) {v}" for k, v in q["options"].items())

    def _quiz_view(self, last=None):
        z = self.quiz
        cur = z["questions"][z["i"]] if z["i"] < len(z["questions"]) else None
        return {"title": z["title"], "index": z["i"], "total": len(z["questions"]), "score": z["score"],
                "question": cur, "last": last}

    def answer_quiz(self, choice: str):
        z = self.quiz
        if not z or z["i"] >= len(z["questions"]):
            return {"status": "no_active_quiz"}
        q = z["questions"][z["i"]]
        c = (choice or "").strip().upper()[:1]
        c = {"ক": "A", "খ": "B", "গ": "C", "ঘ": "D"}.get((choice or "").strip()[:1], c)
        correct = c == q["answer"].strip().upper()[:1]
        if correct:
            z["score"] += 1
        else:
            z["wrong"].append(q.get("topic", ""))
        last = {"your": c, "correct": q["answer"], "ok": correct, "explain": q.get("explain", "")}
        z["i"] += 1
        res = {"correct": correct, "right_answer": q["answer"], "explanation": q.get("explain", ""),
               "score": f"{z['score']}/{z['i']}"}
        if z["i"] < len(z["questions"]):
            res["next_question"] = self._q_text(z["i"])
        else:
            res["finished"] = True
            res["final_score"] = f"{z['score']}/{len(z['questions'])}"
            prog = _load(PROGRESS_FILE, {"quizzes": []})
            prog["quizzes"].append({"date": dt.date.today().isoformat(), "title": z["title"], "score": z["score"],
                                    "total": len(z["questions"]), "weak_topics": [w for w in z["wrong"] if w]})
            _save(PROGRESS_FILE, prog)
        self.ui("quiz", self._quiz_view(last))
        return res

    def get_progress(self):
        prog = _load(PROGRESS_FILE, {"quizzes": []})["quizzes"]
        if not prog:
            return {"note": "No quizzes taken yet."}
        weak = {}
        for q in prog[-40:]:
            for w in q["weak_topics"]:
                weak[w] = weak.get(w, 0) + 1
        total = sum(q["total"] for q in prog[-40:])
        score = sum(q["score"] for q in prog[-40:])
        return {"quizzes_taken": len(prog), "recent_accuracy_percent": round(100 * score / max(total, 1)),
                "recent": prog[-7:], "weakest_topics": sorted(weak, key=lambda k: -weak[k])[:8],
                "streak_days": len({q["date"] for q in prog if q["date"] >= (dt.date.today() - dt.timedelta(days=7)).isoformat()})}

    def analyze_past_questions(self, exam: str, year: str = "", file_hint: str = "", language: str = "Bangla"):
        files = self._pick(file_hint or f"{exam} {year} question", exam)
        prompt = (f"Analyze previous-year questions of '{exam}'{(' for ' + str(year)) if year else ' across recent years'}. "
                  "Give: subject-wise and topic-wise distribution (approximate counts or %), most repeated topics, "
                  "trends over years, what to prioritize, and a 2-week study plan. Name your sources. "
                  f"Write in {language}, Markdown.")
        parts = [self._upload(p) for p in files]
        cfg = None if parts else types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
        text = self._generate(parts + [prompt], cfg)
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        out = NOTES_DIR / re.sub(r'[<>:"/\\|?*]', "_", f"{exam} {year} - question analysis.md".replace("  ", " "))
        out.write_text(text, encoding="utf-8")
        self.ui("notes", {"path": str(out), "title": f"{exam} {year} analysis", "text": text[:20000]})
        return {"status": "saved", "file": str(out), "preview": text[:1500], "used_files": [p.name for p in files]}
