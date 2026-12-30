"""Zia server: serves the app, stores your tasks, and talks to Groq so your key never reaches the browser.

Run:   python krefter_server.py
Open:  http://localhost:8765
Config (.env next to this file):
  GROQ_API_KEY=...        required for AI replies
  GROQ_MODEL=...          optional, default openai/gpt-oss-20b
  ZIA_PASSCODE=...        strongly recommended once the app is online
  HOST=0.0.0.0 / PORT=... optional, for hosting (default 127.0.0.1:8765)
No pip installs required.
"""
import hmac
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "krefter_store.json")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
UPLOADS = os.path.join(HERE, "uploads")
MAX_BODY = 20_000_000
MAX_IMAGE = 20_000_000
IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}  # photos and PDFs
IMAGE_NAME = re.compile(r"^[0-9a-f]{24}\.(jpg|png|webp|pdf)$")


def load_env():
    path = os.path.join(HERE, ".env")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
KEY = os.environ.get("GROQ_API_KEY", "")
MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
PASSCODE = os.environ.get("ZIA_PASSCODE") or os.environ.get("KREFTER_PASSCODE", "")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))
store_lock = threading.Lock()

SYSTEM = """You are Zia, a voice-first personal agent for one person who is BOTH a college student and a startup founder.
You track what they HAVE to do and keep both lives balanced. You are not a tutor: don't explain study topics.
You may give brief, practical advice on what to do first.

The user speaks (speech-to-text, so expect typos and filler). You get today's calendar, their task list and the recent conversation.
Reply with ONLY a JSON object:
{"reply": "<what you say aloud: max 45 words, warm, natural, conversational, no markdown, no lists>",
 "actions": [ ... ]}

Action types:
 {"type":"add","text":"<short clean task title>","side":"student|founder","cat":"<category>","pri":1|2|3,"due":"YYYY-MM-DD or empty"}
 {"type":"done","id":"<id>"}       mark finished
 {"type":"undo","id":"<id>"}       mark pending again
 {"type":"delete","id":"<id>"}     remove
 {"type":"edit","id":"<id>", any of "text","side","cat","pri","due"}   change a task (e.g. move a deadline)
 {"type":"link","url":"https://...","id":"<task id or empty>"}   pin a web link on the board, attached to that task if one is named
 {"type":"note","text":"<the note, as said>","id":"<task id or empty>"}   stick a sticky note on the board, on that task if one is named

Categories: student -> Assignment, Exam, Project, Lab, Other. founder -> Product, Customers, Fundraising, Team, Other.
pri: 3 = urgent/important, 2 = normal, 1 = low.

Rules:
- The words come from speech recognition. Fix obvious mishearings (e.g. "full strike" -> "full stack", "big data analytic" -> "Big Data Analytics"),
  drop filler like "I have", "there is", "institute for", and keep task titles short and clean (2-6 words, Title Case).
- One sentence may contain several tasks: return one add action each.
- If the user gives a web address, pin it with a link action (attach it to the task they mention, if any).
- "Note", "sticky note", "jot down" (a thought to keep, not a task to do) -> a note action.
- Resolve dates ONLY from the calendar given. Leave due empty if none was said.
- Only use ids from the task list. Never invent ids. Use the conversation to resolve "that", "it", "the last one".
- If a request is ambiguous, ask one short question and return no actions.
- For questions (what do I have / what's due / what first / how am I doing) answer from the list with no actions:
  overdue first, then the nearest deadlines; gently flag if student or founder work is being neglected.
- Never claim you changed something you did not put in actions. Don't read out ids or dates in YYYY-MM-DD form; say "Friday", "tomorrow"."""


# Separate boards picked by ?u= (the page sends it from /hari, /keerthi, /indira, /hadriel, /plan, /hadriel/plan); same list as lib/zia.js.
# "single" boards have one parent node ("You") instead of the Student and Founder hubs.
PROFILES = {"": {"name": "", "single": False}, "hari": {"name": "Hari Haran", "single": True}, "keerthi": {"name": "Keerthilakshmi", "single": True}, "indira": {"name": "Indira", "single": True},
            "plan": {"name": "Founder plan", "single": True, "tree": True, "about": "two startup co-founders planning together in their meetings", "cats": ["Other"]},
            "hadriel": {"name": "Hadriel Albert", "single": True},
            "hadriel-plan": {"name": "Hadriel's plan", "single": True, "tree": True, "who": "Hadriel", "about": "Hadriel Albert, who is mapping out their plans", "cats": ["Other"]}}
SINGLE_CATS = ["Exam", "Assignment", "Project", "Lab", "Work", "Personal", "Other"]


def profile_of(raw_path):
    query = urllib.parse.parse_qs(raw_path.split("?", 1)[1] if "?" in raw_path else "")
    u = (query.get("u") or [""])[0].lower()
    return u if u in PROFILES else None


def system_for(u):
    p = PROFILES.get(u) or PROFILES[""]
    if not p["single"]:
        return SYSTEM
    s = SYSTEM.replace(
        "for one person who is BOTH a college student and a startup founder.\nYou track what they HAVE to do and keep both lives balanced.",
        f"for {p.get('about') or p['name']}. You track what they HAVE to do.")
    s = s.replace(',"side":"student|founder"', "").replace(' any of "text","side","cat"', ' any of "text","cat"')
    s = re.sub(r"Categories: student -> .*\n", "Categories: " + ", ".join(p.get("cats") or SINGLE_CATS) + ".\n", s)
    s = s.replace("; gently flag if student or founder work is being neglected", "")
    if p.get("about"):
        s = s.replace("You are not a tutor: don't explain study topics.",
                      "Capture the plan as it is discussed: put the owner's name in an action item's title when one is said (e.g. \"" + p.get("who", "Karthik") + ": email investors\").")
    return s


def tree_system(u):
    """Mind-map boards (/plan): every item is a node with an optional parent node instead of a category."""
    s = system_for(u).replace(',"cat":"<category>"', ',"parent":"<id of the node it goes under, or empty for a new top-level topic>"')
    s = s.replace(' any of "text","cat"', ' any of "text","parent"')
    return re.sub(r"Categories: .*\n", lambda m: (
        "This board is a mind map: topics on the left, ideas, steps and owners branching to the right.\n"
        "Put each new node under the node it belongs to (use ids from the list). A new subject is a top-level topic (empty parent).\n"
        "To build a branch in one go, add the parent first and refer to it as \"new:1\", \"new:2\"... (1 = the first add action in your list).\n"
        "Example: \"add Launch with Landing page and Pricing under it\" -> three add actions: Launch (parent \"\"), Landing page (parent \"new:1\"), Pricing (parent \"new:1\"). Never put a whole branch in one title.\n"), s)


def calendar(today):
    """Next 14 days as 'Friday = 2026-10-23' lines, so the model never has to do date math."""
    try:
        d0 = date.fromisoformat(today)
    except ValueError:
        d0 = date.today()
    rows = []
    for n in range(0, 15):
        d = d0 + timedelta(days=n)
        label = "today" if n == 0 else "tomorrow" if n == 1 else d.strftime("%A") + (" next week" if n > 7 else "")
        rows.append(f"{label} = {d.isoformat()}")
    return d0, "\n".join(rows)


def ask_groq(said, items, today, history, u=""):
    d0, cal = calendar(today)
    pending = [i for i in items if not i.get("done")]
    recent_done = [i for i in items if i.get("done")][-8:]
    lines = [
        f'id={i.get("id")} | {"parent=" + (i.get("parent") or "-") if PROFILES.get(u, {}).get("tree") else ("" if PROFILES.get(u, {}).get("single") else str(i.get("side")) + "/") + str(i.get("cat"))} | "{i.get("text")}" | pri {i.get("pri", 2)} | '
        f'due {i.get("due") or "none"} | {"DONE" if i.get("done") else "pending"}'
        for i in pending + recent_done
    ]
    user = (
        f"Today is {d0.isoformat()} ({d0.strftime('%A')}). Calendar (a bare weekday means its first occurrence):\n{cal}\n\n"
        f"Task list:\n" + ("\n".join(lines) or "(empty)") + f'\n\nUser said: "{said}"'
    )
    messages = [{"role": "system", "content": tree_system(u) if PROFILES.get(u, {}).get("tree") else system_for(u)}]
    for h in history[-8:]:
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str):
            messages.append({"role": h["role"], "content": h["content"][:500]})
    messages.append({"role": "user", "content": user})
    body = {
        "model": MODEL,
        "temperature": 0.3,
        "max_tokens": 1400,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    req = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}", "User-Agent": "zia/2.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = json.loads(data["choices"][0]["message"]["content"])
    return {"reply": str(out.get("reply", "")), "actions": out.get("actions") or []}


def parse_meta(html, base):
    """Title, preview image and description of a web page, for link cards on the board."""
    from html import unescape

    def meta(name):
        tag = re.search(r"<meta[^>]+(?:property|name)=[\"']" + re.escape(name) + r"[\"'][^>]*>", html, re.I)
        m = re.search(r"content=[\"']([^\"']*)[\"']", tag.group(0), re.I) if tag else None
        return unescape(m.group(1)).strip() if m else ""

    t = re.search(r"<title[^>]*>([^<]*)</title>", html, re.I)
    title = meta("og:title") or meta("twitter:title") or (unescape(t.group(1)).strip() if t else "")
    image = meta("og:image") or meta("twitter:image")
    image = urllib.parse.urljoin(base, image) if image else ""
    if not image.startswith("https:"):
        image = ""  # http images would be blocked on an https page
    return {"title": title[:140], "image": image, "description": (meta("og:description") or meta("description"))[:200]}


def link_info(url):
    if not re.match(r"^https?://", url or ""):
        return {"title": "", "image": "", "description": ""}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; ZiaLinkPreview/1.0)", "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=8) as r:
            ctype = r.headers.get("Content-Type", "")
            if "html" not in ctype:
                return {"title": "", "image": url if ctype.startswith("image/") and url.startswith("https:") else "", "description": ""}
            html = r.read(400_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
            return parse_meta(html, r.geturl())
    except Exception:
        return {"title": "", "image": "", "description": ""}


def store_path(u):
    return STORE if not u else os.path.join(HERE, f"krefter_store.{u}.json")


def read_store(u=""):
    with store_lock:
        if not os.path.exists(store_path(u)):
            return {"items": [], "chat": [], "images": [], "rnd": []}
        with open(store_path(u), "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("images", [])
        data.setdefault("rnd", [])
        return data


def write_store(data, u=""):
    with store_lock:
        tmp = store_path(u) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, store_path(u))


# The whiteboards (/board, /hadriel/board): one entry per stroke, note, picture or piece of writing; same behaviour as functions/api/board.js.
BOARDS = {"": os.path.join(HERE, "krefter_store.board.json"), "hadriel": os.path.join(HERE, "krefter_store.board.hadriel.json")}
BOARD_ID = re.compile(r"^[a-z0-9]{6,40}$")


def board_of(raw_path):
    query = urllib.parse.parse_qs(raw_path.split("?", 1)[1] if "?" in raw_path else "")
    return BOARDS.get((query.get("u") or [""])[0].lower())  # None = unknown board


def read_board(path):
    if not os.path.exists(path):
        return {"seq": 0, "objs": {}}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def board_since(path, since):
    with store_lock:
        b = read_board(path)
    rows = sorted(((o["seq"], i, o["v"]) for i, o in b["objs"].items() if o["seq"] > since and (o["v"] is not None or since > 0)), key=lambda r: r[0])
    page = rows[:1500]
    return {"seq": page[-1][0] if page else since, "more": len(page) == 1500, "objs": [{"id": i, "v": v} for _, i, v in page]}


def board_apply(path, ops):
    if not isinstance(ops, list) or not 0 < len(ops) <= 400:
        raise ValueError("bad ops")
    for o in ops:
        if not isinstance(o, dict) or not BOARD_ID.match(str(o.get("id"))) or not (o.get("v") is None or isinstance(o["v"], dict)):
            raise ValueError("bad op")
    with store_lock:
        b = read_board(path)
        for o in ops:
            b["seq"] += 1
            b["objs"][o["id"]] = {"v": o.get("v"), "seq": b["seq"]}
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(b, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, code, obj):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def authed(self):
        if not PASSCODE:
            return True
        got = self.headers.get("X-Zia-Key", "")
        return hmac.compare_digest(got.encode("utf-8"), PASSCODE.encode("utf-8"))

    def read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > MAX_BODY:
            raise ValueError("too large")
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        board = path.rstrip("/").lower() in ("/board", *("/" + u + "/board" for u in BOARDS if u))
        if board or path in ("/", "/index.html", "/krefter.html") or path.strip("/").lower().replace("/", "-") in PROFILES:
            with open(os.path.join(HERE, "public", "board.html" if board else "index.html"), "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(raw)
        elif path == "/zia-board.py":  # the helper coding agents use to draft on the whiteboard
            with open(os.path.join(HERE, "public", "zia-board.py"), "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif path.startswith("/uploads/"):
            # file names are 24 random hex chars, so they can't be guessed or used to escape the folder
            name = path[len("/uploads/"):]
            full = os.path.join(UPLOADS, name)
            if not IMAGE_NAME.match(name) or not os.path.exists(full):
                return self.send_json(404, {"error": "not found"})
            with open(full, "rb") as f:
                raw = f.read()
            ext = name.rsplit(".", 1)[1]
            self.send_response(200)
            self.send_header("Content-Type", {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "pdf": "application/pdf"}[ext])
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(raw)
        elif path == "/api/linkinfo":
            if not self.authed():
                return self.send_json(401, {"error": "locked"})
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            self.send_json(200, link_info((query.get("url") or [""])[0]))
        elif path == "/api/board":
            if not self.authed():
                return self.send_json(401, {"error": "locked"})
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            if board_of(self.path) is None:
                return self.send_json(404, {"error": "unknown board"})
            since = (query.get("since") or ["0"])[0]
            self.send_json(200, board_since(board_of(self.path), int(since) if since.isdigit() else 0))
        elif path == "/api/health":
            self.send_json(200, {"ai": bool(KEY), "model": MODEL, "locked": bool(PASSCODE)})
        elif path == "/api/items":
            if not self.authed():
                return self.send_json(401, {"error": "locked"})
            u = profile_of(self.path)
            if u is None:
                return self.send_json(404, {"error": "unknown profile"})
            self.send_json(200, read_store(u))
        else:
            self.send_json(404, {"error": "not found"})

    def do_PUT(self):
        u = profile_of(self.path)
        if self.path.split("?", 1)[0] != "/api/items" or u is None:
            return self.send_json(404, {"error": "not found"})
        if not self.authed():
            return self.send_json(401, {"error": "locked"})
        try:
            req = self.read_json()
            items = [i for i in req.get("items", []) if isinstance(i, dict)][:2000]
            chat = [m for m in req.get("chat", []) if isinstance(m, dict)][-100:]
            images = [m for m in req.get("images", []) if isinstance(m, dict)][:500]
            # rnd = the plan board's research wall; older pages don't send it, so keep what's stored
            rnd = [m for m in req["rnd"] if isinstance(m, dict)][:1500] if isinstance(req.get("rnd"), list) else read_store(u).get("rnd", [])
            write_store({"items": items, "chat": chat, "images": images, "rnd": rnd}, u)
            self.send_json(200, {"ok": True})
        except Exception as e:
            self.send_json(400, {"error": type(e).__name__})

    def do_DELETE(self):
        name = self.path[len("/api/upload/"):] if self.path.startswith("/api/upload/") else ""
        if not IMAGE_NAME.match(name):
            return self.send_json(404, {"error": "not found"})
        if not self.authed():
            return self.send_json(401, {"error": "locked"})
        full = os.path.join(UPLOADS, name)
        if os.path.exists(full):
            os.remove(full)
        self.send_json(200, {"ok": True})

    def upload(self):
        if not self.authed():
            return self.send_json(401, {"error": "locked"})
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        n = int(self.headers.get("Content-Length", 0))
        if ctype not in IMAGE_TYPES or not 0 < n <= MAX_IMAGE:
            return self.send_json(400, {"error": "send a photo (JPEG, PNG, WebP) or a PDF under 20 MB"})
        os.makedirs(UPLOADS, exist_ok=True)
        name = secrets.token_hex(12) + IMAGE_TYPES[ctype]
        with open(os.path.join(UPLOADS, name), "wb") as f:
            f.write(self.rfile.read(n))
        self.send_json(200, {"url": "/uploads/" + name})

    def do_POST(self):
        if self.path == "/api/upload":
            return self.upload()
        if self.path.split("?", 1)[0] == "/api/board":
            if not self.authed():
                return self.send_json(401, {"error": "locked"})
            if board_of(self.path) is None:
                return self.send_json(404, {"error": "unknown board"})
            try:
                board_apply(board_of(self.path), self.read_json().get("ops"))
                return self.send_json(200, {"ok": True})
            except Exception as e:
                return self.send_json(400, {"error": type(e).__name__})
        u = profile_of(self.path)
        if self.path.split("?", 1)[0] != "/api/chat" or u is None:
            return self.send_json(404, {"error": "not found"})
        if not self.authed():
            return self.send_json(401, {"error": "locked"})
        if not KEY:
            return self.send_json(503, {"error": "GROQ_API_KEY missing in .env"})
        try:
            req = self.read_json()
            said = str(req.get("said", ""))[:600]
            items = [i for i in req.get("items", []) if isinstance(i, dict)][:300]
            history = req.get("history", []) if isinstance(req.get("history"), list) else []
            self.send_json(200, ask_groq(said, items, str(req.get("today", "")), history, u))
        except urllib.error.HTTPError as e:
            self.send_json(502, {"error": f"Groq HTTP {e.code}"})
        except Exception as e:
            self.send_json(500, {"error": type(e).__name__})


if __name__ == "__main__":
    print(f"Zia running at http://localhost:{PORT}")
    print(f"  AI: {'on, ' + MODEL if KEY else 'OFF - add GROQ_API_KEY to .env'}")
    print(f"  Passcode: {'on' if PASSCODE else 'off (set ZIA_PASSCODE in .env before putting this online)'}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
