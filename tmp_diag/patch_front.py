import re
BS = chr(92)


def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


H = 'static/lexcrew.html'
sub(H, '''      <button class="ghost" id="spin">Pause turning</button>
      <button class="ghost" id="replay">Replay last run</button>''', '''      <span class="ghost" id="mode" role="status" aria-live="polite">No run</span>
      <button class="ghost" id="newrun">New run</button>
      <button class="ghost" id="pause" disabled title="Holds the display only; the backend keeps running">Pause display</button>
      <button class="ghost" id="spin">Pause turning</button>
      <button class="ghost" id="replay">Replay last run</button>''')
sub(H, '''  select.ghost {''', '''  #mode { font-weight: 700; letter-spacing: .08em; text-transform: uppercase; font-size: 11.5px; cursor: default; }
  #mode[data-mode="live"] { background: #1f7a3d; color: #fff; border-color: #1f7a3d; }
  #mode[data-mode="replay"] { background: #b26a00; color: #fff; border-color: #b26a00; }
  #mode[data-mode="paused"] { background: #555; color: #fff; }
  select.ghost {''')

A = 'static/lexcrew/agents.js'
sub(A, '''const STATUS_TEXT = { idle: "Idle", queued: "Queued", working: "Working", completed: "Done", failed: "Failed",
                      waiting: "Waiting", awaiting_review: "Needs a lawyer", skipped: "Skipped" };''',
    '''const STATUS_TEXT = { idle: "Idle", queued: "Queued", working: "Working", completed: "Done", failed: "Failed",
                      waiting: "Waiting", awaiting_review: "Human approval needed", skipped: "Skipped" };
// what a working agent is really doing, taken from the last real event it emitted (never from a timer)
const PHASE_TEXT = { retrieving: "Retrieving sources", generating: "Thinking / generating", verifying: "Verifying" };''')
sub(A, '''  Object.assign(person, { status: "idle", since: null, duration: null, evidence: null, task: "", error: "", working: false });''',
    '''  Object.assign(person, { status: "idle", since: null, duration: null, evidence: null, task: "", error: "", working: false,
                          phase: "", activity: "" });''')
sub(A, '''  if (ev.status !== person.status) {
    person.status = ev.status;''', '''  if (type === "model_token") {                                       // real generation progress: roster only, no log line
    person.phase = "generating";
    person.activity = d.tokens_generated + " tokens generated";
    paintRoster();
    return;
  }
  if (type === "model_started") { person.phase = "generating"; person.activity = d.attempt > 1 ? "retry " + d.attempt + ": " + (d.error || "invalid output") : "model call started"; }
  if (type === "retrieval_completed") { person.phase = "retrieving"; person.activity = "retrieved " + ev.evidence_count + " source(s)"; }
  if (type === "verification_completed") { person.phase = "verifying"; person.activity = ev.task_summary; }
  if (type === "started" && /_research$/.test(ev.agent_id)) person.phase = "retrieving";
  if (type === "started" && ev.agent_id === "citation_checker") person.phase = "verifying";
  if (ev.status !== "working") person.phase = "";
  if (ev.status === "skipped") person.activity = ev.task_summary || "not needed for this question";
  if (ev.status === "failed") person.activity = d.error || ev.error_details || "failed";
  if (ev.status !== person.status) {
    person.status = ev.status;''')
sub(A, '''    state.finished = true;
    if (type === "run_completed" && d.run_status !== "declined") fly(person, people.user, live);''', '''    state.finished = true;
    settleUnreached();
    if (type === "run_completed" && d.run_status !== "declined") fly(person, people.user, live);''')
sub(A, '''    cell.status.textContent = STATUS_TEXT[person.status] || person.status;''',
    '''    cell.status.textContent = person.status === "working" && PHASE_TEXT[person.phase] ? PHASE_TEXT[person.phase]
                                                                                       : STATUS_TEXT[person.status] || person.status;''')
sub(A, '''    cell.info.textContent = parts.join(" · ");
    cell.info.title = person.error || person.task || "";''', '''    if (person.activity && ["working", "skipped", "failed", "awaiting_review"].includes(person.status)) parts.push(person.activity);
    cell.info.textContent = parts.join(" · ");
    cell.info.title = person.error || person.task || "";''')
sub(A, '''function clearStage() {''', '''const held = [];                                  // events received while the display is paused (the backend keeps running)
function setMode(mode, label) {
  const badge = $("mode");
  badge.dataset.mode = mode;
  badge.textContent = label;
  $("pause").disabled = !(mode === "live" || mode === "replay" || mode === "paused");
}
function settleUnreached() {
  // a finished run leaves nobody "waiting": agents that never started are shown as skipped with the reason
  for (const person of Object.values(people)) {
    if (person.id === "user" || !["idle", "queued", "waiting"].includes(person.status)) continue;
    person.status = "skipped";
    person.activity = person.activity || "not reached before the run ended";
  }
  paintRoster();
}
function setPaused(on) {
  state.paused = on;
  $("pause").textContent = on ? "Resume display" + (held.length ? " (" + held.length + " new)" : "") : "Pause display";
  if (!on) while (held.length) held.shift()();
  if (state.mode === "live") setMode(on ? "paused" : "live", on ? "Paused (backend still running)" : "Live");
  if (state.mode === "replay") setMode(on ? "paused" : "replay", on ? "Replay paused" : "Replay · recorded");
}

function clearStage() {
  held.length = 0;
  state.paused = false;
  $("pause").textContent = "Pause display";
  setMode("idle", "No run");''')
sub(A, '''const state = { runId: null,''', '''const state = { paused: false, runId: null,''')
sub(A, '''    state.lastSeq = ev.seq;
    applyEvent(ev, true);
  });''', '''    state.lastSeq = ev.seq;
    if (state.paused) { held.push(() => applyEvent(ev, true)); $("pause").textContent = "Resume display (" + held.length + " new)"; }
    else applyEvent(ev, true);
  });''')
sub(A, '''  state.mode = "live";
  state.runId = runId;''', '''  state.mode = "live";
  setMode("live", "Live");
  state.runId = runId;''')
sub(A, '''    state.mode = "replay";
    state.synced = true;''', '''    state.mode = "replay";
    setMode("replay", "Replay · recorded");
    state.synced = true;''')
sub(A, '''  es.addEventListener("end", () => { es.close(); state.es = null; state.finished = true; refreshRuns(); });''',
    '''  es.addEventListener("end", () => { es.close(); state.es = null; state.finished = true; settleUnreached(); refreshRuns(); });''')
sub(A, '''  if (state.mode !== "replay" || !state.replay.length || now < state.nextAt) return;''',
    '''  if (state.mode !== "replay" || state.paused || !state.replay.length || now < state.nextAt) return;''')
sub(A, '''setState("Replay finished. This was a recorded real run."); }, gap);''',
    '''{ settleUnreached(); setState("Replay finished. This was a recorded run, not a live one."); } }, gap);''')
sub(A, '''$("replay").onclick = () => {''', '''$("pause").onclick = () => setPaused(!state.paused);
$("newrun").onclick = () => { clearStage(); history.replaceState(null, "", location.pathname); setState("Ready. Ask a question to start a new live run."); $("box").focus(); };
$("replay").onclick = () => {''')
print("patched")
