import { json, authed, db, BOARDS } from "../../lib/zia.js";

// The whiteboards (/board, and /hadriel/board with ?u=hadriel). Every stroke, sticky note, picture and piece of writing is its own row, so two people
// drawing at once never overwrite each other. `seq` counts changes: a page asks for "everything since N".
const PAGE = 1500, MAX_OPS = 400, MAX_BODY = 1_800_000, MAX_OBJ = 400_000;
const ID = /^[a-z0-9]{6,40}$/;

const tableOf = request => { const u = (new URL(request.url).searchParams.get("u") || "").toLowerCase(); return Object.hasOwn(BOARDS, u) ? BOARDS[u] : null; };
const ready = new Set();
async function open(env, t) { // t is always one of the fixed names in BOARDS, never text from the request
  const d = await db(env);
  if (!ready.has(t)) {
    await d.batch([
      d.prepare(`CREATE TABLE IF NOT EXISTS ${t} (id TEXT PRIMARY KEY, v TEXT, seq INTEGER NOT NULL)`), // v NULL = erased
      d.prepare(`CREATE INDEX IF NOT EXISTS ${t === "board_objs" ? "board_seq" : t + "_seq"} ON ${t} (seq)`)
    ]);
    ready.add(t);
  }
  return d;
}

export async function onRequestGet({ request, env }) {
  if (!authed(request, env)) return json({ error: "locked" }, 401);
  const t = tableOf(request);
  if (!t) return json({ error: "unknown board" }, 404);
  const since = Math.max(0, Math.floor(Number(new URL(request.url).searchParams.get("since")) || 0));
  try {
    const d = await open(env, t);
    const { results } = await d.prepare(`SELECT id, v, seq FROM ${t} WHERE seq > ?1 AND (v IS NOT NULL OR ?1 > 0) ORDER BY seq LIMIT ?2`).bind(since, PAGE).all();
    return json({
      seq: results.length ? results[results.length - 1].seq : since,
      more: results.length === PAGE,
      objs: results.map(r => ({ id: r.id, v: r.v === null ? null : JSON.parse(r.v) }))
    });
  } catch (e) { return json({ error: e.message }, e.status || 500); }
}

// body: { ops: [{ id, v: {...} | null }] }
export async function onRequestPost({ request, env }) {
  if (!authed(request, env)) return json({ error: "locked" }, 401);
  const t = tableOf(request);
  if (!t) return json({ error: "unknown board" }, 404);
  const text = await request.text();
  if (text.length > MAX_BODY) return json({ error: "too large" }, 413);
  let ops;
  try { ops = JSON.parse(text).ops; } catch (e) { return json({ error: "bad json" }, 400); }
  if (!Array.isArray(ops) || !ops.length || ops.length > MAX_OPS) return json({ error: "bad ops" }, 400);
  const rows = [];
  for (const o of ops) {
    if (!o || !ID.test(o.id) || (o.v !== null && (typeof o.v !== "object" || Array.isArray(o.v)))) return json({ error: "bad op" }, 400);
    const v = o.v === null ? null : JSON.stringify(o.v);
    if (v && v.length > MAX_OBJ) return json({ error: "too large" }, 413);
    rows.push({ id: o.id, v });
  }
  try {
    const d = await open(env, t);
    // one statement for the whole list: it is atomic, and the free plan only allows 50 queries per request
    await d.prepare(`INSERT INTO ${t} (id, v, seq)
      SELECT json_extract(value, '$.id'), json_extract(value, '$.v'), (SELECT COALESCE(MAX(seq), 0) FROM ${t}) + key + 1 FROM json_each(?1) WHERE true
      ON CONFLICT(id) DO UPDATE SET v = excluded.v, seq = excluded.seq`).bind(JSON.stringify(rows)).run();
    return json({ ok: true });
  } catch (e) { return json({ error: e.message }, e.status || 500); }
}
