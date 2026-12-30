// Shared code for Zia's Cloudflare Pages Functions (the online version of krefter_server.py).
// Bindings/settings (Cloudflare dashboard -> Pages project -> Settings):
//   DB             D1 database binding (required: tasks, chat and images live here)
//   GROQ_API_KEY   secret, for AI replies
//   GROQ_MODEL     optional, default openai/gpt-oss-20b
//   ZIA_PASSCODE   optional secret; when set, the app asks for it once per device

// Files pinned on the board: photos and PDFs. D1 rows top out at 2 MB, so files are stored in chunks.
export const FILE_TYPES = { "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf" };
export const FILE_NAME = /^[0-9a-f]{24}\.(jpg|png|webp|pdf)$/;
export const MAX_FILE = 20_000_000;
export const CHUNK = 1_800_000;
export const MODEL_DEFAULT = "openai/gpt-oss-20b";

// Separate boards on the same site, picked by ?u= (the page sends it from /hari, /keerthi, /indira, /hadriel, /plan, /hadriel/plan).
// /plan is the owner's shared planning board for meetings with their co-founder.
// "single" boards have one parent node ("You") instead of the Student and Founder hubs.
export const PROFILES = {
  "": { name: "", single: false },
  hari: { name: "Hari Haran", single: true },
  keerthi: { name: "Keerthilakshmi", single: true },
  indira: { name: "Indira", single: true },
  plan: { name: "Founder plan", single: true, tree: true, about: "two startup co-founders planning together in their meetings", cats: ["Other"] },
  hadriel: { name: "Hadriel Albert", single: true },
  "hadriel-plan": { name: "Hadriel's plan", single: true, tree: true, who: "Hadriel", about: "Hadriel Albert, who is mapping out their plans", cats: ["Other"] }
};
// Whiteboards (/board, /hadriel/board), each in its own table.
export const BOARDS = { "": "board_objs", hadriel: "board_objs_hadriel" };
export const SINGLE_CATS = ["Exam", "Assignment", "Project", "Lab", "Work", "Personal", "Other"];
export function profileOf(request) {
  const u = (new URL(request.url).searchParams.get("u") || "").toLowerCase();
  return PROFILES[u] ? u : null; // null = unknown profile
}
export const storeKey = (u, k) => u ? `${u}:${k}` : k;

export function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
}

export function authed(request, env) {
  const pass = env.ZIA_PASSCODE || "";
  if (!pass) return true;
  const got = request.headers.get("X-Zia-Key") || "";
  if (got.length !== pass.length) return false;
  let diff = 0;
  for (let i = 0; i < got.length; i++) diff |= got.charCodeAt(i) ^ pass.charCodeAt(i);
  return diff === 0;
}

let tablesReady = false;
export async function db(env) {
  if (!env.DB) throw Object.assign(new Error("D1 binding 'DB' is missing"), { status: 500 });
  if (!tablesReady) {
    await env.DB.batch([
      env.DB.prepare("CREATE TABLE IF NOT EXISTS store (k TEXT PRIMARY KEY, v TEXT NOT NULL)"),
      env.DB.prepare("CREATE TABLE IF NOT EXISTS images (name TEXT PRIMARY KEY, type TEXT NOT NULL, data BLOB NOT NULL, created INTEGER NOT NULL)"), // older single-row photos
      env.DB.prepare("CREATE TABLE IF NOT EXISTS files (name TEXT PRIMARY KEY, type TEXT NOT NULL, size INTEGER NOT NULL, chunks INTEGER NOT NULL, created INTEGER NOT NULL)"),
      env.DB.prepare("CREATE TABLE IF NOT EXISTS blobs (name TEXT NOT NULL, idx INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (name, idx))")
    ]);
    tablesReady = true;
  }
  return env.DB;
}

export function randomHex(bytes) {
  return [...crypto.getRandomValues(new Uint8Array(bytes))].map(b => b.toString(16).padStart(2, "0")).join("");
}

const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
// Next 14 days as "Friday = 2026-10-23" lines, so the model never has to do date maths.
export function calendar(today) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(today || "");
  const base = m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : Date.now();
  const iso = d => d.toISOString().slice(0, 10);
  const rows = [];
  for (let n = 0; n < 15; n++) {
    const d = new Date(base + n * 864e5);
    const label = n === 0 ? "today" : n === 1 ? "tomorrow" : DAY_NAMES[d.getUTCDay()] + (n > 7 ? " next week" : "");
    rows.push(`${label} = ${iso(d)}`);
  }
  const d0 = new Date(base);
  return { today: iso(d0), weekday: DAY_NAMES[d0.getUTCDay()], cal: rows.join("\n") };
}

const SYSTEM = `You are Zia, a voice-first personal agent for one person who is BOTH a college student and a startup founder.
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
- Never claim you changed something you did not put in actions. Don't read out ids or dates in YYYY-MM-DD form; say "Friday", "tomorrow".`;

// Single-role boards: no student/founder split, one set of categories.
export function systemFor(u) {
  const p = PROFILES[u] || PROFILES[""];
  if (!p.single) return SYSTEM;
  return SYSTEM
    .replace(/for one person who is BOTH a college student and a startup founder\.\nYou track what they HAVE to do and keep both lives balanced\./,
      `for ${p.about || p.name}. You track what they HAVE to do.`)
    .replace(/,"side":"student\|founder"/, "")
    .replace(/ any of "text","side","cat"/, ' any of "text","cat"')
    .replace(/Categories: student -> .*\n/, `Categories: ${(p.cats || SINGLE_CATS).join(", ")}.\n`)
    .replace(/; gently flag if student or founder work is being neglected/, "")
    .replace("You are not a tutor: don't explain study topics.", p.about
      ? `Capture the plan as it is discussed: put the owner's name in an action item's title when one is said (e.g. "${p.who || "Karthik"}: email investors").`
      : "You are not a tutor: don't explain study topics.");
}
// Mind-map boards (/plan): every item is a node with an optional parent node instead of a category.
function treeSystem(u) {
  return systemFor(u)
    .replace(',"cat":"<category>"', ',"parent":"<id of the node it goes under, or empty for a new top-level topic>"')
    .replace(' any of "text","cat"', ' any of "text","parent"')
    .replace(/Categories: .*\n/, "This board is a mind map: topics on the left, ideas, steps and owners branching to the right.\n" +
      "Put each new node under the node it belongs to (use ids from the list). A new subject is a top-level topic (empty parent).\n" +
      "To build a branch in one go, add the parent first and refer to it as \"new:1\", \"new:2\"... (1 = the first add action in your list).\n" +
      "Example: \"add Launch with Landing page and Pricing under it\" -> three add actions: Launch (parent \"\"), Landing page (parent \"new:1\"), Pricing (parent \"new:1\"). Never put a whole branch in one title.\n");
}

export async function askGroq(env, said, items, today, history, u = "") {
  const { today: t, weekday, cal } = calendar(today);
  const pending = items.filter(i => !i.done), recentDone = items.filter(i => i.done).slice(-8);
  const lines = [...pending, ...recentDone].map(i =>
    `id=${i.id} | ${PROFILES[u] && PROFILES[u].tree ? "parent=" + (i.parent || "-") : (PROFILES[u] && PROFILES[u].single ? "" : i.side + "/") + i.cat} | "${i.text}" | pri ${i.pri ?? 2} | due ${i.due || "none"} | ${i.done ? "DONE" : "pending"}`);
  const user = `Today is ${t} (${weekday}). Calendar (a bare weekday means its first occurrence):\n${cal}\n\n` +
    `Task list:\n${lines.join("\n") || "(empty)"}\n\nUser said: "${said}"`;
  const tree = PROFILES[u] && PROFILES[u].tree;
  const messages = [{ role: "system", content: tree ? treeSystem(u) : systemFor(u) }];
  for (const h of history.slice(-8)) {
    if (h && (h.role === "user" || h.role === "assistant") && typeof h.content === "string") messages.push({ role: h.role, content: h.content.slice(0, 500) });
  }
  messages.push({ role: "user", content: user });
  const r = await fetch("https://api.groq.com/openai/v1/chat/completions", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${env.GROQ_API_KEY}` },
    body: JSON.stringify({
      model: env.GROQ_MODEL || MODEL_DEFAULT, temperature: 0.3, max_tokens: 1400, reasoning_effort: "low",
      response_format: { type: "json_object" }, messages
    })
  });
  if (!r.ok) throw Object.assign(new Error(`Groq HTTP ${r.status}`), { status: 502 });
  const data = await r.json();
  const out = JSON.parse(data.choices[0].message.content);
  return { reply: String(out.reply || ""), actions: Array.isArray(out.actions) ? out.actions : [] };
}

// Title, preview image and description of a web page, for link cards on the board.
export function parseMeta(html, base) {
  const decode = t => t.replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;|&#x27;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  const meta = name => {
    const tag = (html.match(new RegExp(`<meta[^>]+(?:property|name)=["']${name}["'][^>]*>`, "i")) || [""])[0];
    const m = tag.match(/content=["']([^"']*)["']/i);
    return m ? decode(m[1]).trim() : "";
  };
  const title = meta("og:title") || meta("twitter:title") || decode(((html.match(/<title[^>]*>([^<]*)<\/title>/i) || [])[1] || "")).trim();
  let image = meta("og:image") || meta("twitter:image");
  try { image = image ? new URL(image, base).href : ""; } catch (e) { image = ""; }
  if (!/^https:/.test(image)) image = ""; // http images would be blocked on an https page
  return { title: title.slice(0, 140), image, description: (meta("og:description") || meta("description")).slice(0, 200) };
}
