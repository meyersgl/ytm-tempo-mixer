// Live DJ: two decks, tempo matched picks, classic blend, Skip, Mix now, Pause both.
import { loadFromFile, loadSaved } from "./library.js";
import { pickNext } from "./picker.js";
import { Deck, STATE, loadYouTubeApi } from "./decks.js";

const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
// Test mode: every song starts 45 seconds before its end, so many transitions can be checked quickly.
const FAST = params.has("fast");
const PRELOAD_SECONDS = 30;     // idle deck loads the next song this long before the mix starts
const SKIP_DROP_SECONDS = 30;   // a song skipped this early drops out for the session
const STALL_SECONDS = 12;       // a deck stuck loading this long is skipped

const app = {
  lib: null,
  decks: [],
  active: null,
  idle: null,
  current: null,
  currentStart: 0,
  next: null,          // { song, window }
  blend: null,         // { from, to, start, dur }
  running: false,
  paused: false,
  pausedAt: 0,
  session: { played: new Set(), dropped: new Set(), bad: new Set() },
  log: [],
  wakeLock: null,
};

function leadSeconds() { return Number($("lead").value); }
function startAt(song) { return FAST ? Math.max(0, (song.duration || 240) - 45) : 0; }
function now() { return performance.now(); }

function fmtTime(s) {
  if (!isFinite(s) || s < 0) s = 0;
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}
function songLabel(s) { return s ? `${s.artist} · ${s.title}` : ""; }
function windowLabel(w) { return w == null ? "closest tempo" : `within ${Math.round(w * 100)}%`; }

function setStatus(text, isError = false) {
  $("status").textContent = text;
  $("status").className = isError ? "error" : "";
}

// ------------------------------------------------------------------ library

async function useLibrary(lib) {
  app.lib = lib;
  const when = lib.generated ? new Date(lib.generated).toLocaleDateString() : "unknown date";
  $("libInfo").textContent = `${lib.songs.length.toLocaleString()} songs loaded (built ${when}).`;
  $("start").disabled = app.decks.length === 0;
}

$("libFile").addEventListener("change", async e => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    await useLibrary(await loadFromFile(file));
    setStatus("Library saved on this device.");
  } catch (err) {
    setStatus(err.message, true);
  }
});

// ------------------------------------------------------------------ picking

function ensureNext() {
  if (app.next) return app.next;
  app.next = pickNext(app.lib.songs, app.current, app.session);
  if (!app.next) {
    // Every song has played: start a new round, keeping dropped and broken songs out.
    app.session.played = new Set(app.current ? [app.current.id] : []);
    addLog({ note: "Played every song; starting a new round." });
    app.next = pickNext(app.lib.songs, app.current, app.session);
  }
  renderNext();
  return app.next;
}

// ------------------------------------------------------------------ transport

function onSongStart(song, window, how) {
  app.current = song;
  app.currentStart = now();
  app.session.played.add(song.id);
  addLog({ song, window, how });
  renderNow();
}

function startBlend(seconds, how) {
  const n = ensureNext();
  if (!n) return;
  app.next = null;
  const from = app.active, to = app.idle;
  to.play(n.song, startAt(n.song), seconds > 0 ? 0 : 100);
  app.blend = { from, to, start: now(), dur: Math.max(0.1, seconds) * 1000 };
  app.active = to;
  app.idle = from;
  onSongStart(n.song, n.window, how);
  renderDecks();
}

function finishBlend() {
  const b = app.blend;
  if (!b) return;
  b.to.setVolume(100);
  b.from.stop();
  app.blend = null;
  renderDecks();
}

function blendStep() {
  const b = app.blend;
  const p = Math.min(1, (now() - b.start) / b.dur);
  // Equal power curve keeps the overall loudness steady through the blend.
  b.to.setVolume(100 * Math.sin(p * Math.PI / 2));
  b.from.setVolume(100 * Math.cos(p * Math.PI / 2));
  if (p >= 1) finishBlend();
}

async function startSession() {
  if (!app.lib) return;
  await requestWakeLock();
  app.running = true;
  app.paused = false;
  const first = ensureNext();
  app.next = null;
  app.active.play(first.song, startAt(first.song), 100);
  onSongStart(first.song, null, "start");
  $("start").hidden = true;
  for (const id of ["skip", "mixnow", "pause"]) $(id).disabled = false;
  setStatus(FAST ? "Running in test mode: songs start 45 seconds before the end." : "Playing.");
}

function skip(reason = "skip") {
  if (!app.running) return;
  if (app.paused) togglePause();
  if (app.blend) { finishBlend(); return; }
  if (reason === "skip" && now() - app.currentStart < SKIP_DROP_SECONDS * 1000 && app.current) {
    app.session.dropped.add(app.current.id);   // rule 7: skipped early, out for the session
  }
  startBlend(1.5, reason);
}

function mixNow() {
  if (!app.running || app.blend) return;
  if (app.paused) togglePause();
  startBlend(leadSeconds(), "mix now");
}

function togglePause() {
  if (!app.running) return;
  app.paused = !app.paused;
  const live = app.blend ? [app.blend.from, app.blend.to] : [app.active];
  if (app.paused) {
    app.pausedAt = now();
    live.forEach(d => d.pause());
    $("pause").textContent = "Resume";
    setStatus("Paused.");
  } else {
    const gap = now() - app.pausedAt;
    if (app.blend) app.blend.start += gap;
    app.currentStart += gap;
    live.forEach(d => d.resume());
    $("pause").textContent = "Pause both";
    setStatus("Playing.");
  }
}

// ------------------------------------------------------------------ main loop

function tick() {
  if (!app.running) return;
  renderProgress();
  if (app.paused) return;
  if (app.blend) { blendStep(); return; }

  const a = app.active;
  const dur = a.duration() || (app.current && app.current.duration) || 0;
  const remaining = dur - a.time();
  const lead = leadSeconds();
  const n = ensureNext();

  if (a.state === STATE.PLAYING && dur > 0) {
    if (n && remaining <= lead + PRELOAD_SECONDS && (!app.idle.song || app.idle.song.id !== n.song.id)) {
      app.idle.preload(n.song, startAt(n.song));
    }
    if (remaining <= lead) startBlend(lead, "blend");
  }

  // Dead air guard: a deck stuck loading too long is skipped.
  const stuck = [STATE.BUFFERING, STATE.UNSTARTED, STATE.CUED].includes(a.state);
  if (stuck && now() - a.stateSince > STALL_SECONDS * 1000) {
    if (app.current) app.session.bad.add(app.current.id);
    addLog({ note: `Stalled loading ${songLabel(app.current)}; skipped.` });
    a.stateSince = now();
    startBlend(0.5, "stalled");
  }
}

function onState(deck, s) {
  renderDecks();
  if (!app.running) return;
  if (app.blend && deck === app.blend.from && s === STATE.ENDED) { finishBlend(); return; }
  if (deck === app.active && !app.blend) {
    if (s === STATE.ENDED) startBlend(0.5, "ended");          // never leave silence
    // Paused or resumed with the player's own controls.
    if (s === STATE.PAUSED && !app.paused) { app.paused = true; app.pausedAt = now(); $("pause").textContent = "Resume"; }
    if (s === STATE.PLAYING && app.paused) { app.paused = false; $("pause").textContent = "Pause both"; }
  }
}

function onError(deck, code) {
  const song = deck.song;
  if (!song) return;
  app.session.bad.add(song.id);
  const why = { 2: "bad video id", 5: "player error", 100: "video removed or private",
                101: "embedding not allowed", 150: "embedding not allowed" }[code] || `error ${code}`;
  addLog({ note: `Could not play ${songLabel(song)} (${why}); skipped.` });
  if (!app.running) return;
  if (deck === app.idle) {                       // failed while preloading: pick a different next song
    if (app.next && app.next.song.id === song.id) app.next = null;
    deck.stop();
    return;
  }
  if (app.blend && deck === app.blend.to) {      // new song failed mid blend: keep the old one going
    const from = app.blend.from;
    app.blend = null;
    from.setVolume(100);
    app.active = from;
    app.idle = deck;
    app.current = from.song;
    deck.stop();
    renderNow();
    return;
  }
  startBlend(0.5, "error");
}

// ------------------------------------------------------------------ wake lock

async function requestWakeLock() {
  try {
    if ("wakeLock" in navigator) app.wakeLock = await navigator.wakeLock.request("screen");
  } catch { /* not available; the screen setting decides */ }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && app.running) requestWakeLock();
});

// ------------------------------------------------------------------ log and rendering

function addLog(entry) {
  const row = { at: new Date().toISOString(), ...entry };
  app.log.push(row);
  const li = document.createElement("li");
  if (entry.song) {
    li.textContent = `${new Date().toLocaleTimeString()}  ${songLabel(entry.song)}  ${entry.song.bpm} BPM` +
      (entry.window !== undefined && entry.how !== "start" ? `  (${windowLabel(entry.window)}, ${entry.how})` : "");
  } else {
    li.textContent = `${new Date().toLocaleTimeString()}  ${entry.note}`;
    li.className = "note";
  }
  $("history").prepend(li);
}

function downloadLog() {
  const head = "time,artist,title,bpm,window,how,note\n";
  const q = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const rows = app.log.map(r => [r.at, r.song && r.song.artist, r.song && r.song.title, r.song && r.song.bpm,
    r.window == null ? "" : r.window, r.how, r.note].map(q).join(",")).join("\n");
  const url = URL.createObjectURL(new Blob([head + rows], { type: "text/csv" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `play-log-${new Date().toISOString().slice(0, 19).replace(/:/g, "")}.csv` });
  a.click();
  URL.revokeObjectURL(url);
}

function renderNow() {
  $("nowSong").textContent = app.current ? songLabel(app.current) : "Nothing playing";
  $("nowBpm").textContent = app.current ? `${app.current.bpm} BPM` : "";
  renderNext();
}

function renderNext() {
  $("nextSong").textContent = app.next ? `${songLabel(app.next.song)}  ${app.next.song.bpm} BPM (${windowLabel(app.next.window)})` : "Picked when the current song starts";
}

function renderDecks() {
  for (const d of app.decks) {
    const tag = $(`tag${d.name}`);
    tag.textContent = d === app.active ? "LIVE" : (d.preloaded || d.preloading) ? "READY" : "IDLE";
    tag.className = `tag ${tag.textContent.toLowerCase()}`;
  }
}

function renderProgress() {
  const a = app.active;
  if (!a || !app.current) return;
  const dur = a.duration() || app.current.duration || 0;
  $("nowTime").textContent = `${fmtTime(a.time())} / ${fmtTime(dur)}`;
}

// ------------------------------------------------------------------ start up

$("lead").addEventListener("input", () => { $("leadValue").textContent = `${$("lead").value} s`; });
$("start").addEventListener("click", startSession);
$("skip").addEventListener("click", () => skip("skip"));
$("mixnow").addEventListener("click", mixNow);
$("pause").addEventListener("click", togglePause);
$("pickAnother").addEventListener("click", () => {
  if (!app.lib || app.blend) return;
  const old = app.next;
  app.next = null;
  app.next = pickNext(app.lib.songs, app.current, app.session, new Set(old ? [old.song.id] : [])) || old;
  if (app.idle && app.idle.song && old && app.idle.song.id === old.song.id) app.idle.stop();
  renderNext();
});
$("downloadLog").addEventListener("click", downloadLog);

(async function init() {
  if (FAST) $("fastNote").hidden = false;
  const saved = await loadSaved();
  if (saved) await useLibrary(saved);
  await loadYouTubeApi();
  const handlers = { onState, onError };
  app.decks = [new Deck("A", "deckA", handlers), new Deck("B", "deckB", handlers)];
  await Promise.all(app.decks.map(d => d.ready));
  [app.active, app.idle] = app.decks;
  renderDecks();
  if (app.lib) $("start").disabled = false;
  setStatus(app.lib ? "Ready. Press Start." : "Load your library.json to begin.");
  setInterval(tick, 250);
})();
