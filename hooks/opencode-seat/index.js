// hooks/opencode-seat/index.js -- the seat-state facts for an OpenCode seat.
//
// An OpenCode 2.0.14 plugin (the v2 shape: a default-exported {id, setup}), installed per
// launch: adapters/opencode.sh `interactive` names this directory in OPENCODE_CONFIG_CONTENT,
// beside the rulebook, so every seat carries that launch's hooks and nothing is written into
// the user's own ~/.config/opencode.  The package.json beside this file pins ESM: without
// `"type": "module"` the imports below load only where Node auto-detects module syntax, and
// an older Node would fail the plugin and silently cost the seat its hooks.  Headless worker
// turns never load it -- the launch variable is dropped from every run environment -- and
// where one still does (a hand run from a seat's own shell), hooks/seat-state.sh writes
// nothing without $AGENTKIT_SESSION.
//
// What it reports, translated to the one protocol hooks/seat-state.sh speaks for every
// harness (adapters/opencode.toml maps the names to states):
//   session.inbox.enqueued where the item is a user message -> UserPromptSubmit, with its text
//     and the session it went into, for the seat to follow (opencode.py `follow`)
//   session.execution.succeeded                           -> Stop, with the session id, the
//     turn's last `session.text.ended` text as `last_assistant_message` when non-blank, and
//     the background work the harness records for it still running; none for a subagent's
//     session (`recorded`)
//   session.execution.failed                              -> StopFailure, with the same
//   session.execution.interrupted                         -> Interrupt, with the session id
//   permission.asked                                         -> PermissionRequest, with the
//     action as the kind (a seat opened with --auto is never asked, but the fact is wired
//     for one opened without it)
// session.renamed also restores ak's title below; deltas and config updates are ignored.
//
// And before the `question` tool opens its dialog, the gate hooks/orchestrator-stop.sh is asked
// whether a finished seat's question is refused (`stop.question_refused`), as a PreToolUse hook
// asks it: the reason it gives is thrown, which 2.1.1 hands the model as the tool's error.
//
// And ak's title, on the session this launch's receipt names: the directory
// agentkit/harness/opencode.py named in $AGENTKIT_OPENCODE_RECEIPT, into which ak alone writes
// the session the seat is in (`follow`), never one another seat holds; and into that receipt,
// the question forms open in that session (`publishForms`).
//
// And `/ak-model <provider/model[#variant]> <effort>`, the line the adapter's [switch] types to
// move the seat: its session switches to that model at the id's own variant, else the effort,
// as a launch runs it, and no turn starts (2.2.4).
//
// Every failure is silent: a hook that fails loudly is a harness that stops.
import { spawnSync } from "node:child_process";
import { readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// The hook beside this plugin in the checkout, whatever directory the seat runs from.
const SEAT_STATE = fileURLToPath(new URL("../seat-state.sh", import.meta.url));
// The end-of-turn gate, which also answers whether the seat may ask.
const GATE = fileURLToPath(new URL("../orchestrator-stop.sh", import.meta.url));
// This launch's receipt, or none where the seat was not opened by agentkit.
const RECEIPT = process.env.AGENTKIT_OPENCODE_RECEIPT || "";
// The harness (2.1.1) runs its plugins on Bun 1.4.2, which offers Node's SQLite module.  A
// runtime offering none leaves its record unread.
const sqlite = await import("node:sqlite").catch(() => null);

function send(payload) {
  // Synchronously: an end-of-turn fact handed to a background child races the server's own
  // shutdown and loses, while a hundred milliseconds of hook runtime costs the event stream
  // nothing -- these events observe, they never gate.  hooks/seat-state.sh reads its JSON on
  // stdin and always exits 0; a hook that cannot be handed its fact says nothing at all.
  try {
    spawnSync(SEAT_STATE, [], { input: JSON.stringify(payload),
      stdio: ["pipe", "ignore", "ignore"], timeout: 5000 });
  } catch {
    // The hook left before its fact arrived; nothing here re-sends one.
  }
}

// Why the seat's question goes nowhere, or null where it may ask: the gate's PreToolUse answer,
// in PreToolUse's spelling.  A gate that cannot answer lets the question through.
export function refusal() {
  try {
    const run = spawnSync(GATE, [], {
      input: JSON.stringify({ hook_event_name: "PreToolUse", tool_name: "question" }),
      encoding: "utf8", stdio: ["pipe", "pipe", "ignore"], timeout: 10000 });
    const answer = JSON.parse(run.stdout || "null")?.hookSpecificOutput;
    return answer?.permissionDecision === "deny"
      && typeof answer.permissionDecisionReason === "string"
      ? answer.permissionDecisionReason : null;
  } catch {
    return null;
  }
}

// The plugin owns the API connection, so naming never types into a composer. The receipt
// pairs a request generation with the prompted session: a late reply or an earlier use of
// the same name cannot confirm a newer request. Polling also catches ak renames at idle.
// A tick whose applied file already confirms its request is quiet: no API call, no write.
// A rename event always verifies, since the title may have changed under a matching ack.
function titleSync(ctx) {
  let busy = false;
  let queued = false;
  async function run(verify = false) {
    if (!RECEIPT) return;
    if (busy) {
      if (verify) queued = true;
      return;
    }
    busy = true;
    try {
      const request = readFileSync(join(RECEIPT, "title-request.json"), "utf8");
      const { title, id } = JSON.parse(request);
      const sessionID = readFileSync(join(RECEIPT, "session"), "utf8").trim();
      if (typeof title !== "string" || !title.trim() || typeof id !== "string"
        || !/^ses_[0-9A-Za-z]+$/.test(sessionID)) return;
      if (!verify && confirmed(title, id, sessionID)) return;
      let info = await ctx.session.get({ sessionID });
      if (info?.id !== sessionID || info.parentID != null) return;
      if (info.title !== title) {
        rmSync(join(RECEIPT, "title-applied.json"), { force: true });
        await ctx.session.update({ sessionID, title });
        info = await ctx.session.get({ sessionID });
      }
      if (info?.id !== sessionID || info.title !== title || info.parentID != null
        || readFileSync(join(RECEIPT, "session"), "utf8").trim() !== sessionID
        || readFileSync(join(RECEIPT, "title-request.json"), "utf8") !== request) return;
      if (confirmed(title, id, sessionID)) return;
      const next = join(RECEIPT, "title-applied.next");
      writeFileSync(next, JSON.stringify({ title, id, sessionID }));
      renameSync(next, join(RECEIPT, "title-applied.json"));
    } catch {
      // A missing receipt or a refused update waits for the next tick, never a typed retry.
    } finally {
      busy = false;
      if (queued) {
        queued = false;
        await run(true);
      }
    }
  }
  return run;
}

// The question forms open in each session the receipt has named, as OpenCode 2.4.6 lists them
// (`ctx.session.form.list`), published in the receipt for opencode.card as `forms.json`:
// {sessionID: [{id, at, text, back}]} in the list's order, `at` when this plugin first saw it and
// `back` when it found it again after a list published empty.
// The live list is the one truth: an interrupt leaves opencode.db's question part running.
// Each session keeps its own list, so a slow read of one the seat left never erases another's,
// and the server reads one at a time, whichever copy of this module asks (a config reload loads
// it again, a read perhaps still out), so a slow read never lands after a later one of its session.
// Once read, a list that fails twice running is published empty until it can be read again: what
// cannot be read asks nobody (the owner, 21 Dec 2026).  `reads.known` is what was last published,
// and `reads.unread` keeps such a list's forms meanwhile, so a question found again is still the
// one first seen before.
const reads = globalThis[Symbol.for("agentkit.seat.forms")] ??= { out: false, waiting: null };
async function publishForms(ctx) {
  if (reads.out) {
    reads.waiting = ctx;
    return;
  }
  reads.out = true;
  try {
    const sessionID = readFileSync(join(RECEIPT, "session"), "utf8").trim();
    if (!/^ses_[0-9A-Za-z]+$/.test(sessionID)) return;
    const read = async () => (await ctx.session.form.list({ sessionID })).map((form) => {
      if (!form.id) throw new Error("a form without its id is a list not read");
      return { id: form.id, text: form.fields?.find((field) => typeof field?.description === "string"
        && field.description.trim())?.description ?? "" };
    });
    const listed = await read().catch(read).catch(() => null);
    const file = join(RECEIPT, "forms.json");
    let known = reads.known;
    let was;
    try {
      was = readFileSync(file, "utf8");
      known ??= Object.fromEntries(Object.entries(JSON.parse(was)).filter(([, forms]) =>
        Array.isArray(forms) && forms.every((form) => form?.id && Number.isFinite(form.at))));
    } catch {
      // none published yet, or none to read back
    }
    const unread = reads.unread ??= {};
    const last = unread[sessionID] ?? known?.[sessionID];
    if (!listed && !last) return;                      // never read yet: opencode.db speaks for it
    const now = Date.now() / 1000;
    const shown = { ...known, [sessionID]: (listed ?? []).map(({ id, text }) => {
      const seen = last?.find((form) => form.id === id);
      return { id, at: seen?.at ?? now, text, back: seen && unread[sessionID] ? now : seen?.back };
    }) };
    if (JSON.stringify(shown) !== was) {
      writeFileSync(join(RECEIPT, "forms.next"), JSON.stringify(shown));
      renameSync(join(RECEIPT, "forms.next"), file);
    }
    reads.known = shown;
    unread[sessionID] = listed ? undefined : last;
  } catch {
    // No session yet, or a failed write: the list stays as it was.
  } finally {
    reads.out = false;
    const next = reads.waiting;
    reads.waiting = null;
    if (next) await publishForms(next);
  }
}

// Whether this process writes the launch's form list: its first setup claims it, the plugin set
// up again in that server (a config reload) finds its own claim, and a nested OpenCode, which
// inherits the receipt, finds another's.
function claimed() {
  if (!RECEIPT) return false;
  const claim = join(RECEIPT, "forms-writer");
  try {
    writeFileSync(claim, String(process.pid), { flag: "wx" });
  } catch {
    // Claimed already, by this process or another.
  }
  try {
    return readFileSync(claim, "utf8") === String(process.pid);
  } catch {
    return false;
  }
}

// Whether the applied file already confirms this request on this session: the shape
// agentkit/harness/opencode.py accepts, exactly, so a stale or foreign ack never quiets.
function confirmed(title, id, sessionID) {
  try {
    const applied = JSON.parse(readFileSync(join(RECEIPT, "title-applied.json"), "utf8"));
    return applied !== null && typeof applied === "object" && applied.title === title
      && applied.id === id && applied.sessionID === sessionID
      && Object.keys(applied).length === 3;
  } catch {
    return false;
  }
}

// That Stop or StopFailure once the harness's own record of its session is read.  A subagent's session names
// its parent there, and its end is no end of the seat's turn: sent, it would read the seat as
// stopped while its turn goes on, dropping the work the seat holds.  Any other Stop goes with
// the background work still running for its session, as the `background_tasks` every harness's
// Stop hands over (`lifecycle.handed_over`): from the moment a background shell or subagent
// leaves its turn until its end is handed back, the harness keeps a
// `job.background/<notification>` row in its database's kv table (Job.background), `running`
// until it ends.  The plugin API reads neither.  A process that dies leaves its rows `running`:
// 2.1.1 resumes or cancels them only when it starts as the managed service (SessionRestart),
// never standalone, as a seat runs.  Every write stamps the row's time_updated, so a row last
// written before this process began is a dead one's, and none of its work runs.  A record that
// cannot be read leaves the Stop as it is: unread work is no evidence that none is running.
// The database is found where the harness itself finds it.
function recorded(stop) {
  if (!sqlite) return stop;
  const share = process.env.XDG_DATA_HOME || join(homedir(), ".local/share");
  const file = resolve(share, "opencode", process.env.OPENCODE_DB || "opencode.db");
  let db;
  try {
    db = new sqlite.DatabaseSync(file, { readOnly: true });
    const parent = db.prepare("SELECT parent_id FROM session_v2 WHERE id = ?");
    if (parent.get(stop.session_id)?.parent_id) return null;
    const jobs = db.prepare("SELECT value FROM kv WHERE key LIKE 'job.background/%' "
      + "AND time_updated >= ?").all(Math.floor(performance.timeOrigin));
    const work = [];
    for (const { value } of jobs) {
      const job = JSON.parse(value);
      const how = job?.status === "running" ? job.recovery : null;
      if (how?.kind === "shell" && how.sessionID === stop.session_id) {
        work.push({ id: how.shellID, type: "shell", status: "running",
          description: how.command, command: how.command });
      } else if (how?.kind === "subagent" && how.parentSessionID === stop.session_id) {
        work.push({ id: how.childSessionID, type: "subagent", status: "running",
          description: how.description, agent_type: how.agent });
      }
    }
    return { ...stop, background_tasks: work };
  } catch {
    return stop;
  } finally {
    db?.close();
  }
}

// All tabs report their ends. Use the same conversation as the question reader:
// the launch receipt can lag the seat record or be missing entirely.
function otherSession(sessionID) {
  const seat = process.env.AGENTKIT_SESSION;
  if (!seat) return false;
  const repo = fileURLToPath(new URL("../../", import.meta.url));
  return spawnSync("python3", ["-I", "-c", `
import sys
sys.path.insert(0, sys.argv[1])
from agentkit import config
from agentkit.harness import opencode
owned = opencode.conversation(config.resolved_record(sys.argv[2]) or {})
sys.exit(0 if owned and owned != sys.argv[3] else 1)
`, repo, seat, sessionID], { stdio: "ignore", timeout: 5000 }).status === 0;
}

// The fact one harness event becomes, or null when the seat does not report it.  With a `said`
// map (one per setup, keyed by sessionID), the plugin remembers each session's last
// `session.text.ended` text from `session.execution.started` to its end (dropped on start and
// on succeeded, failed or interrupted) so `Stop` carries `last_assistant_message` for
// `turn_end.unpark` (OpenCode 2.4.2, 30 Nov 2026).  The owner, 20 Nov 2026, asked whether ak
// should un-park an account as soon as a session finishes a turn on it: "Yes, build it";
// 26 Nov 2026: "All should work the same way with ak."
export function seatFact(event, said) {
  if (event === null || typeof event !== "object") return null;
  const data = event.data;
  if (data === null || typeof data !== "object") return null;
  if (said && typeof data.sessionID === "string") {
    if (event.type === "session.execution.started") said.delete(data.sessionID);
    else if (event.type === "session.text.ended" && typeof data.text === "string") {
      said.set(data.sessionID, data.text);
    }
  }
  if (event.type === "session.inbox.enqueued"
    && data.item !== null && typeof data.item === "object"
    && data.item.type === "user"
    && data.item.payload !== null && typeof data.item.payload === "object"
    && typeof data.item.payload.text === "string") {
    return { hook_event_name: "UserPromptSubmit", message: data.item.payload.text,
      session_id: data.sessionID };
  }
  // A failed execution ends the turn as StopFailure, as Claude Code and Grok Build name it, so
  // its look settles the seat's account at once rather than waiting up to three minutes for the
  // tick (26 Nov 2026, OpenCode 2.4.2 against a loopback 429 free-limit refusal).  The owner,
  // 19 Nov 2026: "Obvisouly the account should switch if another has usage remaining. This should
  // happen as fast as possible."; 26 Nov 2026: "All should work the same way with ak."
  const end = {
    "session.execution.succeeded": "Stop",
    "session.execution.failed": "StopFailure",
    "session.execution.interrupted": "Interrupt",
  }[event.type];
  if (end && typeof data.sessionID === "string") {
    const answer = said?.get(data.sessionID);
    said?.delete(data.sessionID);
    if (otherSession(data.sessionID)) return null;
    // Reject every Unicode/Python whitespace (e.g. U+0085 NEL, missed by `.trim()`), and replace
    // lone UTF-16 surrogates so JSON.stringify never emits invalid escapes that jq rejects.
    return end === "Stop" && typeof answer === "string"
      && /[^\p{White_Space}\u001c-\u001f\ufeff]/u.test(answer)
      ? { hook_event_name: end, session_id: data.sessionID,
        last_assistant_message: answer.toWellFormed() }
      : { hook_event_name: end, session_id: data.sessionID };
  }
  if (event.type === "permission.asked" && typeof data.action === "string") {
    const resources = Array.isArray(data.resources)
      ? data.resources.filter((name) => typeof name === "string") : [];
    return { hook_event_name: "PermissionRequest", tool_name: data.action,
      message: [data.action, ...resources].join(" ") };
  }
  return null;
}

// The model `/ak-model`'s text names, in switchModel's shape, or null for any other text.
function modelNamed(text) {
  const [ref, effort, ...rest] = typeof text === "string" ? text.trim().split(/\s+/) : [];
  const [, providerID, id, own] = /^([^/#]+)\/([^#]+)(?:#(.+))?$/.exec(ref ?? "") ?? [];
  return id && effort && !rest.length ? { providerID, id, variant: own ?? effort } : null;
}

export default {
  id: "agentkit.seat",
  async setup(ctx) {
    console.log("[agentkit.seat] reporting seat-state facts to hooks/seat-state.sh");
    const controller = new AbortController();
    // A version with no tool hook asks as it always did.
    const gate = Promise.resolve()
      .then(() => ctx.tool.hook("execute.before", (call) => {
        if (call?.tool !== "question") return;
        const reason = refusal();
        if (reason) throw new Error(reason);
      }))
      .catch(() => null);
    // A version whose plugins add no commands adds none.
    const command = Promise.resolve()
      .then(() => ctx.command.transform((commands) => commands.add({
        name: "ak-model", description: "Switch this session to a model and variant (agentkit)",
        execute: async ({ sessionID, prompt }) => {
          const model = modelNamed(prompt?.text);
          try {
            if (model) await ctx.session.switchModel({ sessionID, model });
          } catch {
            // Refused: the seat's next answer names the model it stayed on (watch.follow_model).
          }
        } })))
      .catch(() => null);
    const syncTitle = titleSync(ctx);
    const syncForms = claimed() ? () => publishForms(ctx) : async () => {};
    const sync = () => Promise.all([syncTitle(), syncForms()]);
    const said = new Map();
    const timer = setInterval(sync, 1000);
    timer.unref();
    void sync();
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          try {
            // Generated and owner titles use this same event in 2.0.14. Both give way
            // to ak's name; neither is evidence that the owner renamed the seat.
            if (event.type === "session.renamed") void syncTitle(true);
            if (/^(form\.|session\.execution\.interrupted$)/.test(event.type)) void syncForms();
            const fact = seatFact(event, said);
            const sent = fact?.hook_event_name === "Stop" || fact?.hook_event_name === "StopFailure"
              ? recorded(fact) : fact;
            if (sent) send(sent);
          } catch {
            // One fact that cannot be shaped costs that fact, never the subscription.
          }
        }
      } catch {
        // The stream ended, the server with it; the cleanup below runs on unload.
      }
    })();
    return () => {
      clearInterval(timer);
      controller.abort();
      for (const added of [gate, command]) added.then((hook) => hook?.dispose?.()).catch(() => {});
    };
  },
};
