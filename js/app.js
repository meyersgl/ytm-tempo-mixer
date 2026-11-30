// Live DJ: two decks, tempo matched picks, Back to Back pairs, artist gap, target tempo,
// three mix styles, Up next with reshuffle, Skip, Mix now, Pause both.
import { loadFromFile, loadSaved } from "./library.js?v=11";
import { pickNext, pairMap, normArtist, tempoDistance, endBpm, bpmLabel, UP_NEXT, FEEL_LIMITS } from "./picker.js?v=11";
import { initExport } from "./export.js?v=11";
import { Deck, STATE, loadYouTubeApi } from "./decks.js?v=11";

const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
// Test mode: every song starts 45 seconds before its end, so many transitions can be checked quickly.
const FAST = params.has("fast");
const PRELOAD_SECONDS = 30;     // idle deck loads the next song this long before the mix starts
const SKIP_DROP_SECONDS = 30;   // a song skipped this early drops out for the session
const STALL_SECONDS = 12;       // a deck stuck loading this long is skipped
const CUT_SECONDS = 1;          // a quick cut starts this close to the end and takes this long
const BIG_JUMP = 0.08;          // a tempo change bigger than this gets a quick cut
const STYLE_NAMES = { classic: "classic blend", under: "fade under", cut: "quick cut" };

const app = {
  lib: null,
  byId: new Map(),
  pairs: new Map(),
  decks: [],
  active: null,
  idle: null,
  current: null,
  currentStart: 0,
  queue: [],           // Up next: [{ song, window, aim, pair, gap }]
  recent: [],          // normalized artists played this session, oldest first
  blend: null,         // { from, to, start, dur, style }
  running: false,
  paused: false,
  pausedAt: 0,
  session: { played: new Set(), dropped: new Set(), bad: new Set() },
  log: [],
  wakeLock: null,
};

function leadSeconds() { return Number($("lead").value); }
function targetTempo() { const t = Number($("target").value); return t >= 40 && t <= 250 ? t : 0; }
function startAt(song) { return FAST ? Math.max(0, (song.duration || 240) - 45) : 0; }
function now() { return performance.now(); }

function fmtTime(s) {
  if (!isFinite(s) || s < 0) s = 0;
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}
function songLabel(s) { return s ? `${s.artist} · ${s.title}` : ""; }
function pickLabel(p) {
  if (p.pair) return "Back to Back";
  if (p.aim == null) return "first pick";
  const tempo = p.window == null ? "closest tempo" : `within ${Math.round(p.window * 100)}%`;
  const feel = p.feel === FEEL_LIMITS[0] ? "same feel" : p.feel === "closest" ? "closest feel" : p.feel ? "similar feel" : "";
  return feel ? `${tempo}, ${feel}` : tempo;
}

function setStatus(text, isError = false) {
  $("status").textContent = text;
  $("status").className = isError ? "error" : "muted";
}

// ------------------------------------------------------------------ library

async function useLibrary(lib) {
  app.lib = lib;
  app.byId = new Map(lib.songs.map(s => [s.id, s]));
  app.pairs = pairMap(lib.pairs);
  const when = lib.generated ? new Date(lib.generated).toLocaleDateString() : "unknown date";
  $("libInfo").textContent = `${lib.songs.length.toLocaleString()} songs, ${app.pairs.size} Back to Back pairs (built ${when}).`;
  $("start").disabled = app.decks.length === 0;
  resetQueue();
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

// ------------------------------------------------------------------ Up next

function fillQueue() {
  if (!app.lib || app.queue.length >= UP_NEXT) return;
  let prev = app.current;
  const recent = [...app.recent];
  const avoid = new Set(app.queue.map(q => q.song.id));
  for (const q of app.queue) { recent.push(normArtist(q.song.artist)); prev = q.song; }
  while (app.queue.length < UP_NEXT) {
    const p = pickNext(app.lib.songs, prev, { ...app.session, avoid, recent, pairs: app.pairs,
      byId: app.byId, target: targetTempo() });
    if (!p) {
      if (app.queue.length || !app.current || app.session.played.size <= 1) break;
      // Every song has played: start a new round, keeping dropped and broken songs out.
      app.session.played = new Set([app.current.id]);
      addLog({ note: "Played every song; starting a new round." });
      continue;
    }
    app.queue.push(p);
    avoid.add(p.song.id);
    recent.push(normArtist(p.song.artist));
    prev = p.song;
  }
  renderQueue();
}

/** Throw away Up next and pick again, unloading a song the idle deck had ready. */
function resetQueue() {
  if (app.blend) return;
  const first = app.queue[0];
  app.queue = [];
  if (first && app.idle && app.idle.song && app.idle.song.id === first.song.id) app.idle.stop();
  fillQueue();
  renderDecks();
}

function nextPick() {
  fillQueue();
  return app.queue[0] || null;
}

/** Pairs and big tempo jumps get a quick cut; otherwise the chosen style. */
function styleFor(p) {
  if (p.pair) return "cut";
  if (app.current && tempoDistance(p.song.bpm, endBpm(app.current)) > BIG_JUMP) return "cut";
  return $("style").value;
}

// ------------------------------------------------------------------ transport

function onSongStart(p, how, style) {
  app.current = p.song;
  app.currentStart = now();
  app.session.played.add(p.song.id);
  app.recent.push(normArtist(p.song.artist));
  addLog({ song: p.song, pick: p, how, style });
  renderNow();
}

function startBlend(seconds, how, style) {
  const n = nextPick();
  if (!n) return;
  app.queue.shift();
  const from = app.active, to = app.idle;
  to.play(n.song, startAt(n.song), seconds > 0 ? 0 : 100);
  app.blend = { from, to, start: now(), dur: Math.max(0.1, seconds) * 1000, style };
  app.active = to;
  app.idle = from;
  onSongStart(n, how, style);
  fillQueue();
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
  let up, down;
  if (b.style === "under") {
    // New song comes up fast; the old one drops away quickly and tails off underneath.
    up = Math.sin(Math.min(1, p / 0.35) * Math.PI / 2);
    down = (1 - p) * (1 - p);
  } else {
    // Equal power curve keeps the overall loudness steady (classic blend and quick cut).
    up = Math.sin(p * Math.PI / 2);
    down = Math.cos(p * Math.PI / 2);
  }
  b.to.setVolume(100 * up);
  b.from.setVolume(100 * down);
  if (p >= 1) finishBlend();
}

async function startSession() {
  if (!app.lib) return;
  await requestWakeLock();
  app.running = true;
  app.paused = false;
  const first = nextPick();
  app.queue.shift();
  app.active.play(first.song, startAt(first.song), 100);
  onSongStart(first, "start", "");
  fillQueue();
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
  startBlend(1.5, reason, "classic");
}

function mixNow() {
  if (!app.running || app.blend) return;
  if (app.paused) togglePause();
  const n = nextPick();
  if (!n) return;
  const style = styleFor(n);
  startBlend(style === "cut" ? CUT_SECONDS : leadSeconds(), "mix now", style);
}

function liveDecks() {
  return app.blend ? [app.blend.from, app.blend.to] : [app.active];
}

function setPaused(paused) {
  if (!app.running || app.paused === paused) return;
  app.paused = paused;
  if (paused) {
    app.pausedAt = now();
    liveDecks().forEach(d => { if (d.state !== STATE.PAUSED) d.pause(); });
    $("pause").textContent = "Resume";
    setStatus("Paused.");
    addLog({ note: "Paused." });
  } else {
    const gap = now() - app.pausedAt;
    addLog({ note: `Resumed after ${Math.round(gap / 1000)} s.` });
    if (app.blend) app.blend.start += gap;
    app.currentStart += gap;
    liveDecks().forEach(d => { if (d.state !== STATE.PLAYING) d.resume(); });
    $("pause").textContent = "Pause both";
    setStatus("Playing.");
  }
}

/** Leave the paused state without touching the decks (the caller starts the next song). */
function clearPause() {
  if (!app.paused) return;
  app.paused = false;
  addLog({ note: `Resumed after ${Math.round((now() - app.pausedAt) / 1000)} s.` });
  $("pause").textContent = "Pause both";
  setStatus("Playing.");
}

function togglePause() { setPaused(!app.paused); }

// ------------------------------------------------------------------ main loop

function tick() {
  if (!app.running) return;
  renderProgress();
  if (app.paused) return;
  if (app.blend) { blendStep(); return; }

  const a = app.active;
  const dur = a.duration() || (app.current && app.current.duration) || 0;
  const remaining = dur - a.time();
  const n = nextPick();

  if (n && a.state === STATE.PLAYING && dur > 0) {
    const style = styleFor(n);
    const mix = style === "cut" ? CUT_SECONDS : leadSeconds();
    if (remaining <= mix + PRELOAD_SECONDS && (!app.idle.song || app.idle.song.id !== n.song.id)) {
      app.idle.preload(n.song, startAt(n.song));
      renderDecks();
    }
    if (remaining <= mix) startBlend(mix, "auto", style);
  }

  // Dead air guard: a deck stuck loading too long is skipped.
  const stuck = [STATE.BUFFERING, STATE.UNSTARTED, STATE.CUED].includes(a.state);
  if (stuck && now() - a.stateSince > STALL_SECONDS * 1000) {
    if (app.current) app.session.bad.add(app.current.id);
    addLog({ note: `Stalled loading ${songLabel(app.current)}; skipped.` });
    a.stateSince = now();
    startBlend(0.5, "stalled", "classic");
  }
}

function onState(deck, s, buffering = false) {
  renderDecks();
  if (!app.running) return;
  const live = liveDecks().includes(deck);
  if (s === STATE.ENDED) {
    if (app.blend && deck === app.blend.from) { finishBlend(); return; }
    if (deck === app.active || (app.blend && deck === app.blend.to)) {
      // Never leave silence, even if the song ran out while the mixer thought it was paused.
      if (app.blend) finishBlend();
      clearPause();
      startBlend(0.5, "ended", "classic");
    }
    return;
  }
  if (live) {
    // Paused or played with a player's own controls: the other deck follows.
    if (s === STATE.PAUSED) setPaused(true);
    if (s === STATE.PLAYING) setPaused(false);
    return;
  }
  // The idle deck was started by hand (it holds the next song, muted): switch to it now.
  if (s === STATE.PLAYING && !buffering && deck === app.idle && !app.blend) {
    const n = nextPick();
    if (n && deck.song && n.song.id === deck.song.id) {
      deck.preloaded = true;               // play() then keeps the copy that is already playing
      clearPause();
      app.active.pause();
      startBlend(CUT_SECONDS, "by hand", "cut");
    } else {
      deck.pause();                        // not the next pick; leave it alone
    }
  }
}

function onError(deck, code) {
  const song = deck.song;
  if (!song) return;
  app.session.bad.add(song.id);
  const why = { 2: "bad video id", 5: "player error", 100: "video removed or private",
                101: "embedding not allowed", 150: "embedding not allowed" }[code] || `error ${code}`;
  addLog({ note: `Could not play ${songLabel(song)} (${why}); skipped.` });
  if (!app.running) { resetQueue(); return; }
  if (deck === app.idle) {                       // failed while preloading: pick again
    deck.stop();
    resetQueue();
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
    resetQueue();
    return;
  }
  startBlend(0.5, "error", "classic");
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
  const row = { at: new Date().toISOString(), target: targetTempo() || "", ...entry };
  app.log.push(row);
  const li = document.createElement("li");
  if (entry.song) {
    li.textContent = `${new Date().toLocaleTimeString()}  ${songLabel(entry.song)}  ${bpmLabel(entry.song)} BPM` +
      (entry.how !== "start" ? `  (${pickLabel(entry.pick)}, ${STYLE_NAMES[entry.style] || entry.style}, ${entry.how})` : "");
  } else {
    li.textContent = `${new Date().toLocaleTimeString()}  ${entry.note}`;
    li.className = "note";
  }
  $("history").prepend(li);
}

function downloadLog() {
  const head = "time,id,artist,title,bpm,duration,energy,acoustic,window,feel,aim,pair,gap,target,how,style,note\n";
  const q = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const rows = app.log.map(r => {
    const s = r.song || {}, p = r.pick || {};
    return [r.at, s.id, s.artist, s.title, s.bpm, s.duration, s.energy, s.acoustic, p.window, p.feel,
      p.aim && p.aim.toFixed(1),
      p.pair ? "yes" : "", p.gap, r.target, r.how, r.style, r.note].map(q).join(",");
  }).join("\n");
  const url = URL.createObjectURL(new Blob([head + rows], { type: "text/csv" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `play-log-${new Date().toISOString().slice(0, 19).replace(/:/g, "")}.csv` });
  a.click();
  URL.revokeObjectURL(url);
}

function renderNow() {
  $("nowSong").textContent = app.current ? songLabel(app.current) : "Nothing playing";
  $("nowBpm").textContent = app.current ? `${bpmLabel(app.current)} BPM` : "";
}

function renderQueue() {
  const ol = $("queue");
  ol.replaceChildren();
  if (!app.queue.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = app.lib ? "Nothing left to pick." : "Load your library to see picks.";
    ol.append(li);
    return;
  }
  for (const p of app.queue) {
    const li = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = songLabel(p.song);
    const meta = document.createElement("span");
    meta.className = "muted";
    meta.textContent = ` ${bpmLabel(p.song)} BPM, ${pickLabel(p)}`;
    li.append(name, meta);
    if (p.pair) li.className = "pair";
    ol.append(li);
  }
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

// ------------------------------------------------------------------ settings and start up

const SETTINGS_KEY = "ytm-tempo-mixer-settings";
function saveSettings() {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify({ lead: $("lead").value, style: $("style").value, target: $("target").value }));
}
function loadSettings() {
  try {
    const s = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}");
    if (s.lead) $("lead").value = s.lead;
    if (s.style) $("style").value = s.style;
    if (s.target !== undefined) $("target").value = s.target;
  } catch { /* ignore bad saved settings */ }
  $("leadValue").textContent = `${$("lead").value} s`;
}

$("lead").addEventListener("input", () => { $("leadValue").textContent = `${$("lead").value} s`; saveSettings(); });
$("style").addEventListener("change", saveSettings);
$("target").addEventListener("change", () => { saveSettings(); resetQueue(); });
$("start").addEventListener("click", startSession);
$("skip").addEventListener("click", () => skip("skip"));
$("mixnow").addEventListener("click", mixNow);
$("pause").addEventListener("click", togglePause);
$("reshuffle").addEventListener("click", resetQueue);
$("downloadLog").addEventListener("click", downloadLog);

(async function init() {
  if (FAST) { $("fastNote").hidden = false; window.mixer = { app, pickNext }; }   // test hooks
  initExport(() => app.lib, targetTempo);
  loadSettings();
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
