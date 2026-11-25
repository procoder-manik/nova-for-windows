"""Notion: search, read, open, create and append pages via the official Notion API.

Setup (once): notion.so/profile/integrations -> New integration (Internal) -> copy the secret
-> paste in Nova Settings. Then in Notion open the pages Nova may use -> ••• -> Connections -> add it.
"""
import datetime as dt
import json
import os
import re
import urllib.error
import urllib.request

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
_cfg = {"token": "", "news_parent": ""}


def configure(token: str, news_parent: str = ""):
    _cfg["token"] = (token or "").strip()
    _cfg["news_parent"] = news_parent or ""


def _req(method, path, body=None):
    if not _cfg["token"]:
        raise RuntimeError("NOTION_NOT_CONNECTED")
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": "Bearer " + _cfg["token"], "Notion-Version": VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=25) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Notion error {e.code}: {e.read().decode(errors='ignore')[:300]}")


def _not_connected():
    return {"status": "not_connected",
            "note": "Notion isn't connected yet. Tell the user: open Nova Settings -> Notion, paste an integration "
                    "secret from notion.so/profile/integrations, then in Notion share the pages with that integration "
                    "(page ••• -> Connections)."}


def _title(obj):
    if obj.get("object") == "database" and isinstance(obj.get("title"), list):
        return "".join(x.get("plain_text", "") for x in obj["title"]) or "Untitled"
    props = obj.get("properties", {})
    for p in props.values():
        if p.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in p.get("title", [])) or "Untitled"
    t = obj.get("title")
    if isinstance(t, list):
        return "".join(x.get("plain_text", "") for x in t) or "Untitled"
    return "Untitled"


def _rt(text):
    out = []
    for i in range(0, len(text), 1900):
        out.append({"type": "text", "text": {"content": text[i:i + 1900]}})
    return out or [{"type": "text", "text": {"content": ""}}]


def md_to_blocks(md: str):
    blocks = []
    for line in md.splitlines():
        raw = line.rstrip()
        if not raw.strip():
            continue
        t = re.sub(r"\*\*(.+?)\*\*", r"\1", raw.strip())
        m = re.match(r"^(#{1,3})\s+(.*)", t)
        if m:
            kind = f"heading_{len(m.group(1))}"
            blocks.append({"object": "block", "type": kind, kind: {"rich_text": _rt(m.group(2))}})
        elif re.match(r"^[-*•]\s+", t):
            blocks.append({"object": "block", "type": "bulleted_list_item",
                           "bulleted_list_item": {"rich_text": _rt(re.sub(r"^[-*•]\s+", "", t))}})
        elif re.match(r"^\d+[.)]\s+", t):
            blocks.append({"object": "block", "type": "numbered_list_item",
                           "numbered_list_item": {"rich_text": _rt(re.sub(r"^\d+[.)]\s+", "", t))}})
        elif t.startswith("http"):
            blocks.append({"object": "block", "type": "bookmark", "bookmark": {"url": t.split()[0]}})
        else:
            blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": _rt(t)}})
    return blocks


def _append_blocks(page_id, blocks):
    for i in range(0, len(blocks), 90):
        _req("PATCH", f"/blocks/{page_id}/children", {"children": blocks[i:i + 90]})


def notion_search(query: str = ""):
    try:
        r = _req("POST", "/search", {"query": query, "page_size": 15,
                                     "sort": {"direction": "descending", "timestamp": "last_edited_time"}})
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}
    items = [{"title": _title(o), "id": o["id"], "type": o["object"], "url": o.get("url", "")} for o in r.get("results", [])]
    if not items:
        return {"results": [], "note": "Nothing found. The page may not be shared with Nova's integration (page ••• -> Connections)."}
    return {"results": items}


def _find_page(page: str):
    page = page.strip()
    if re.fullmatch(r"[0-9a-fA-F-]{32,36}", page):
        return page, page
    m = re.search(r"([0-9a-f]{32})(?:\?|$)", page.replace("-", ""))
    if "notion.so" in page and m:
        return m.group(1), page
    res = notion_search(page).get("results") or []
    pages = [x for x in res if x["type"] == "page"]
    if not pages:
        return None, None
    exact = [x for x in pages if x["title"].strip().lower() == page.lower()]
    best = (exact or pages)[0]
    return best["id"], best["title"]


def notion_read(page: str):
    try:
        pid, title = _find_page(page)
        if not pid:
            return {"status": "not_found", "note": f"No page '{page}' visible to Nova."}
        lines, cursor = [], None
        while True:
            q = f"/blocks/{pid}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            r = _req("GET", q)
            for b in r.get("results", []):
                t = b["type"]
                rich = b.get(t, {}).get("rich_text") or b.get(t, {}).get("text") or []
                txt = "".join(x.get("plain_text", "") for x in rich)
                if t == "child_page":
                    txt = "[sub-page] " + b["child_page"].get("title", "")
                elif t == "child_database":
                    txt = "[database] " + b["child_database"].get("title", "")
                elif t.startswith("heading"):
                    txt = "## " + txt
                elif t in ("bulleted_list_item", "numbered_list_item", "to_do"):
                    txt = "- " + txt
                if txt:
                    lines.append(txt)
            if not r.get("has_more") or len(lines) > 400:
                break
            cursor = r.get("next_cursor")
        return {"title": title, "content": "\n".join(lines)[:12000]}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def notion_open(page: str):
    try:
        res = notion_search(page).get("results") or []
        hit = next((x for x in res if x["title"].strip().lower() == page.strip().lower()), res[0] if res else None)
        if not hit:
            return {"status": "not_found"}
        url = hit["url"]
        try:
            os.startfile(url.replace("https://", "notion://"))     # opens in the Notion app
        except Exception:
            os.startfile(url)
        return {"status": "opened", "title": hit["title"]}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def notion_create_page(title: str, content: str = "", parent: str = ""):
    try:
        parent_id = None
        if parent:
            parent_id, _ = _find_page(parent)
        if not parent_id:
            res = [x for x in (notion_search("").get("results") or []) if x["type"] == "page"]
            if not res:
                return {"status": "no_parent", "note": "Nova can't see any Notion page. Share at least one page with the integration."}
            parent_id = res[0]["id"]
        blocks = md_to_blocks(content)
        page = _req("POST", "/pages", {"parent": {"page_id": parent_id},
                                       "properties": {"title": {"title": [{"text": {"content": title[:200]}}]}},
                                       "children": blocks[:90]})
        if len(blocks) > 90:
            _append_blocks(page["id"], blocks[90:])
        return {"status": "created", "title": title, "url": page.get("url"), "id": page.get("id")}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def notion_append(page: str, content: str):
    try:
        pid, title = _find_page(page)
        if not pid:
            return {"status": "not_found"}
        _append_blocks(pid, md_to_blocks(content))
        return {"status": "appended", "page": title}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def notion_save_news(content: str, title: str = ""):
    """Save a news digest as a new dated page inside a 'Nova Daily News' page (created if missing)."""
    try:
        res = notion_search("Nova Daily News").get("results") or []
        home = next((x for x in res if x["type"] == "page" and x["title"].strip() == "Nova Daily News"), None)
        if home:
            home_id = home["id"]
        else:
            made = notion_create_page("Nova Daily News", "Daily news digests saved by Nova.", _cfg.get("news_parent", ""))
            if made.get("status") != "created":
                return made
            home_id = made["id"]
        title = title or dt.date.today().strftime("News – %d %B %Y")
        return notion_upsert_page(title, content, home_id)     # same day -> update, not a duplicate
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


# ---------------------------------------------------------------- editing existing pages
def _children(pid):
    out, cursor = [], None
    while True:
        r = _req("GET", f"/blocks/{pid}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else ""))
        out += r.get("results", [])
        if not r.get("has_more"):
            return out
        cursor = r.get("next_cursor")


def notion_replace(page: str, content: str):
    """Replace the whole text of an existing page (keeps sub-pages and databases)."""
    try:
        pid, title = _find_page(page)
        if not pid:
            return {"status": "not_found", "note": f"No page '{page}' visible to Nova."}
        for b in _children(pid):
            if b["type"] not in ("child_page", "child_database"):
                _req("DELETE", f"/blocks/{b['id']}")
        _append_blocks(pid, md_to_blocks(content))
        return {"status": "updated", "page": title}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def _child_page(parent_id, title):
    for b in _children(parent_id):
        if b["type"] == "child_page" and b["child_page"].get("title", "").strip().lower() == title.strip().lower():
            return b["id"]
    return None


def notion_upsert_page(title: str, content: str, parent: str = ""):
    """Update the page with this title under the parent if it exists, otherwise create it."""
    try:
        parent_id = None
        if parent:
            parent_id, _ = _find_page(parent)
        if parent_id:
            existing = _child_page(parent_id, title)
            if existing:
                for b in _children(existing):
                    if b["type"] not in ("child_page", "child_database"):
                        _req("DELETE", f"/blocks/{b['id']}")
                _append_blocks(existing, md_to_blocks(content))
                return {"status": "updated", "title": title, "id": existing}
        return notion_create_page(title, content, parent_id or parent)
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}


def notion_add_to_database(database: str, title: str, content: str = "", date: str = ""):
    """Add (or update) an entry in a Notion database - e.g. a calendar - on a date (YYYY-MM-DD, default today)."""
    try:
        r = _req("POST", "/search", {"query": database, "filter": {"property": "object", "value": "database"}, "page_size": 10})
        dbs = r.get("results", [])
        if not dbs:
            return {"status": "not_found", "note": f"No database '{database}' visible to Nova (share it with the integration)."}
        db = next((d for d in dbs if _title(d).strip().lower() == database.strip().lower()), dbs[0])
        props = db.get("properties", {})
        title_prop = next((k for k, v in props.items() if v.get("type") == "title"), "Name")
        date_prop = next((k for k, v in props.items() if v.get("type") == "date"), None)
        day = date or dt.date.today().isoformat()
        flt = {"property": title_prop, "title": {"equals": title}}
        if date_prop:
            flt = {"and": [flt, {"property": date_prop, "date": {"equals": day}}]}
        found = _req("POST", f"/databases/{db['id']}/query", {"filter": flt, "page_size": 1}).get("results", [])
        if found:
            pid = found[0]["id"]
            for b in _children(pid):
                if b["type"] not in ("child_page", "child_database"):
                    _req("DELETE", f"/blocks/{b['id']}")
            _append_blocks(pid, md_to_blocks(content))
            return {"status": "updated", "database": _title(db), "title": title, "date": day, "url": found[0].get("url")}
        properties = {title_prop: {"title": [{"text": {"content": title[:200]}}]}}
        if date_prop:
            properties[date_prop] = {"date": {"start": day}}
        blocks = md_to_blocks(content)
        page = _req("POST", "/pages", {"parent": {"database_id": db["id"]}, "properties": properties, "children": blocks[:90]})
        if len(blocks) > 90:
            _append_blocks(page["id"], blocks[90:])
        return {"status": "created", "database": _title(db), "title": title, "date": day, "url": page.get("url"),
                "note": "" if date_prop else "This database has no date column, so it won't show on a calendar."}
    except RuntimeError as e:
        return _not_connected() if "NOT_CONNECTED" in str(e) else {"status": "error", "error": str(e)}
