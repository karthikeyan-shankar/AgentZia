"""Draft on the Zia whiteboard from Claude Code, Codex or any other coding agent. Python 3.8+, nothing to install.

  python zia-board.py help                 this text
  python zia-board.py show                 what is on the board now: ids, places, words
  python zia-board.py draft plan.json      put things on the board ("-" reads stdin)
  python zia-board.py erase ID [ID ...]    take things off the board (only when the owner asks)

Options:  --site URL   another copy of the site (default https://zia.sprintevent.co.in)
          --board NAME somebody else's whiteboard, e.g. hadriel for /hadriel/board (default: the owner's /board)
          --at X,Y     where the draft's 0,0 goes (default: empty space to the right of what is there)

plan.json is a JSON list. The board draws items in list order, as if someone is writing them.

  {"write": "Launch plan", "size": 48, "color": "blue"}            marker writing: titles, side notes, short lines
  {"key": "a", "note": "Landing page by Friday", "color": "yellow"} sticky note: one idea each
  {"key": "b", "note": "Email 20 users"}
  {"link": ["a", "b"], "color": "red"}                              arrow from a to b

Fields
  key     your own name for an item, used by links in the same file. Links also accept ids from "show".
  color   writing and links: black, blue, red, green.   notes: yellow, pink, blue, green, orange
  size    writing only, letter height. 48 title, 30 heading, 22 side note (default 30)
  width   writing only: wrap long lines at this width. Otherwise use \\n
  w, h    notes only (default 190 x 190). Text shrinks to fit, then the note grows taller
  x, y    top-left corner, x to the right, y down. Leave out BOTH on every item and they are laid out for you:
          each "write" starts a new line, notes follow in rows of four.
  id      change something already on the board: {"id": "<from show>", "note": "new words"}; only the fields given change

Drafting well: it is somebody's office whiteboard, not a document. One title, a few headings, notes of 3 to 12 words,
arrows only where one thing really leads to another. Leave 50 or more between notes so arrows have room.
Never erase or change what the owner put there unless they ask.
"""
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

BOARD = ""  # set by --board
INK, PAPER = ("black", "blue", "red", "green"), ("yellow", "pink", "blue", "green", "orange")
GAP = 60


def stop(msg):
    sys.exit("zia-board: " + msg)


def call(site, path, body=None):
    headers = {"Content-Type": "application/json", "User-Agent": "zia-board/1"}
    if os.environ.get("ZIA_PASSCODE"):
        headers["X-Zia-Key"] = os.environ["ZIA_PASSCODE"]
    if BOARD:
        path += ("&" if "?" in path else "?") + "u=" + BOARD
    req = urllib.request.Request(site + path, data=None if body is None else json.dumps(body).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        stop(f"the board answered {e.code}: {e.read().decode('utf-8', 'replace')[:200]}")
    except (urllib.error.URLError, ValueError) as e:
        stop(f"can't reach the board at {site}: {e}")


def load(site):
    objs, since = {}, 0
    while True:
        d = call(site, f"/api/board?since={since}")
        for o in d["objs"]:
            objs.pop(o["id"], None)
            try:
                if o["v"] and (o["v"]["t"] != "link" or (o["v"]["a"], o["v"]["b"])):
                    box(o["v"])
                    objs[o["id"]] = o["v"]
            except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
                pass  # a broken entry; the board page skips these too
        since = d["seq"]
        if not d["more"]:
            return objs


def save(site, ops):
    for i in range(0, len(ops), 300):
        call(site, "/api/board", {"ops": ops[i:i + 300]})


def box(o):
    """x0, y0, x1, y1. The width of writing is an estimate; the browser has the font."""
    if o.get("t") == "link":
        return None
    if o.get("t") == "ink":
        xs, ys = o["p"][0::2], o["p"][1::2]
        return min(xs), min(ys), max(xs), max(ys)
    if o.get("t") == "text":
        f, wrap = o["f"], o.get("w")
        lines = o["s"].split("\n")
        n = sum(max(1, math.ceil(len(s) * f * .52 / wrap)) for s in lines) if wrap else len(lines)
        return o["x"], o["y"], o["x"] + (wrap or max(map(len, lines)) * f * .52), o["y"] + n * f * 1.3
    return o["x"], o["y"], o["x"] + o["w"], o["y"] + o["h"]


def new_id():
    return "ai" + format(int(time.time() * 1000), "x") + "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))


def number(item, k, default=None):
    v = item.get(k, default)
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
        stop(f'"{k}" must be a number in {json.dumps(item, ensure_ascii=False)}')
    return v


def colour(item, allowed, default):
    c = item.get("color", default)
    if c not in allowed:
        stop(f'color "{c}" is not one of {", ".join(allowed)} in {json.dumps(item, ensure_ascii=False)}')
    return c


def change(item, old):
    v = dict(old)
    words = item.get("note", item.get("write"))
    if words is not None:
        if "s" not in v:
            stop(f'{item["id"]} has no words to change')
        v["s"] = str(words)
    if "color" in item and "c" in v:
        v["c"] = colour(item, PAPER if v["t"] == "note" else INK, None)
    for name, field in (("x", "x"), ("y", "y"), ("w", "w"), ("h", "h"), ("size", "f"), ("width", "w")):
        if name in item and v["t"] != "link":
            v[field] = number(item, name)
    return v


def draft(site, items, at):
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        stop("the draft must be a JSON list of items (see: python zia-board.py help)")
    board = load(site)
    placed = [i for i in items if "id" not in i and "link" not in i]
    given = [("x" in i and "y" in i) for i in placed]
    if any("x" in i or "y" in i for i in placed) and not all(given):
        stop("give x and y on every item, or on none of them")
    boxes = [b for b in map(box, board.values()) if b]
    if at is None:
        at = (max(b[2] for b in boxes) + 160, min(b[1] for b in boxes)) if boxes else (0, 0)
        if placed and all(given):  # start the draft's own corner there, wherever its 0,0 was
            at = (at[0] - min(i["x"] for i in placed), at[1] - min(i["y"] for i in placed)) if boxes else at
    keys, ops, z = {}, [], int(time.time() * 1000)
    cx, cy, row, col = 0, 0, 0, 0  # automatic layout
    for n, item in enumerate(items):
        kinds = [k for k in ("note", "write", "link") if k in item]
        if "id" in item:
            if item["id"] not in board:
                stop(f'nothing on the board has id {item["id"]}')
            ops.append({"id": item["id"], "v": change(item, board[item["id"]])})
            continue
        if len(kinds) != 1:
            stop(f'each item needs exactly one of "note", "write" or "link": {json.dumps(item, ensure_ascii=False)}')
        if kinds[0] == "link":
            continue
        if kinds[0] == "write":
            v = {"t": "text", "c": colour(item, INK, "black"), "f": number(item, "size", 30), "s": str(item["write"])}
            if "width" in item:
                v["w"] = number(item, "width")
        else:
            v = {"t": "note", "c": colour(item, PAPER, "yellow"), "w": number(item, "w", 190), "h": number(item, "h", 190), "r": round(random.uniform(-1.6, 1.6), 1), "s": str(item["note"])}
        if any(v.get(k) is not None and v[k] <= 0 for k in ("f", "w", "h")):
            stop(f"sizes must be more than 0: {json.dumps(item, ensure_ascii=False)}")
        if "x" in item:
            v["x"], v["y"] = number(item, "x"), number(item, "y")
        else:
            if v["t"] == "text" or col == 4:
                cx, cy, row, col = 0, cy + row, 0, 0
            v["x"], v["y"] = cx, cy
            b = box(v)
            if v["t"] == "text":
                cy += b[3] - b[1] + 18
            else:
                cx, row, col = cx + v["w"] + GAP, max(row, v["h"] + GAP), col + 1
        v["x"], v["y"], v["z"] = round(v["x"] + at[0], 2), round(v["y"] + at[1], 2), z + n
        i = new_id()
        if "key" in item:
            if str(item["key"]) in keys:
                stop(f'the key "{item["key"]}" is used twice')
            keys[str(item["key"])] = i
        ops.append({"id": i, "v": v})
    for n, item in enumerate(items):
        if "link" not in item or "id" in item:
            continue
        ends = item["link"]
        if not isinstance(ends, list) or len(ends) != 2:
            stop(f'"link" needs two ends: {json.dumps(item, ensure_ascii=False)}')
        ids = [keys.get(str(e), str(e)) for e in ends]
        for e, i in zip(ends, ids):
            if i not in keys.values() and i not in board:
                stop(f'the link end "{e}" is neither a key in this draft nor an id on the board')
        if ids[0] == ids[1]:
            stop(f'"link" needs two different ends: {json.dumps(item, ensure_ascii=False)}')
        ops.append({"id": new_id(), "v": {"t": "link", "c": colour(item, INK, "black"), "a": ids[0], "b": ids[1], "z": z + n}})
    save(site, ops)
    new = [(o["id"], o["v"], box(o["v"])) for o in ops if o["v"]["t"] != "link"]
    print(f"{len(ops)} items are on the board: {site}{BOARD and '/' + BOARD}/board")
    for i, v, b in new:
        print(f'  {i}  x={b[0]:.0f} y={b[1]:.0f}  {v.get("s", "")[:60]!r}')
    mine = {i for i, _, _ in new}
    rest = [(i, v, box(v)) for i, v in board.items() if i not in mine and v.get("t") in ("note", "text", "pic")]
    for n, (i, v, b) in enumerate(new):
        for j, w, c in new[n + 1:] + rest:
            if b[0] < c[2] and c[0] < b[2] and b[1] < c[3] and c[1] < b[3]:
                print(f'  overlap: {v.get("s", "")[:30]!r} ({i}) and {w.get("s", w["t"])[:30]!r} ({j})')


def show(site):
    board = load(site)
    if not board:
        print("The board is empty.")
    for i, o in sorted(board.items(), key=lambda e: e[1].get("z", 0)):
        if o["t"] == "link":
            print(f'{i}  link  {o["a"]} -> {o["b"]}  {o.get("c", "")}')
            continue
        b, kind = box(o), {"text": "write", "ink": "drawing", "pic": "picture"}.get(o["t"], o["t"])
        print(f'{i}  {kind}  x={b[0]:.0f} y={b[1]:.0f} to {b[2]:.0f},{b[3]:.0f}  {o.get("c", "")}  {json.dumps(o.get("s", ""), ensure_ascii=False)}')


def main():
    global BOARD
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    args, site, at = sys.argv[1:], os.environ.get("ZIA_SITE", "https://zia.sprintevent.co.in"), None
    for flag in ("--site", "--board", "--at"):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                stop(flag + " needs a value")
            value = args[i + 1]
            del args[i:i + 2]
            if flag == "--site":
                site = value.rstrip("/")
            elif flag == "--board":
                if not re.match(r"^[a-z]+$", value):
                    stop("--board is a name such as hadriel")
                BOARD = value
            else:
                if not re.match(r"^-?\d+(\.\d+)?,-?\d+(\.\d+)?$", value):
                    stop("--at needs X,Y, for example --at=0,500 or --at 0,500")
                at = tuple(map(float, value.split(",")))
    cmd = args[0] if args else "help"
    if cmd == "show":
        show(site)
    elif cmd == "draft" and len(args) == 2:
        try:
            raw = sys.stdin.buffer.read().decode("utf-8-sig") if args[1] == "-" else open(args[1], encoding="utf-8-sig").read()
            items = json.loads(raw)
        except (OSError, ValueError) as e:
            stop(f"can't read the draft: {e}")
        draft(site, items, at)
    elif cmd == "erase" and len(args) > 1:
        board = load(site)
        missing = [i for i in args[1:] if i not in board]
        if missing:
            stop("nothing on the board has id " + ", ".join(missing))
        ids = set(args[1:])
        ids |= {i for i, o in board.items() if o["t"] == "link" and (o["a"] in ids or o["b"] in ids) or o.get("on") in ids}
        save(site, [{"id": i, "v": None} for i in ids])
        print(f"Erased {len(ids)} (including arrows and writing attached to them).")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
