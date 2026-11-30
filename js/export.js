// Export mode: plan a whole set with the Live DJ rules, then save it as a private YouTube playlist
// that plays in the YouTube Music app (background play with Premium).
// Uses only the documented YouTube Data API v3. Quota: playlists.insert 50, playlistItems.insert 50 per song,
// playlists.list 1, playlists.delete 50.
import { pickNext, pairMap, normArtist, tempoDistance, bpmLabel } from "./picker.js?v=11";

const API = "https://www.googleapis.com/youtube/v3/";
const MARKER = "Made by YTM Tempo Mixer.";      // only playlists with this description are ever deleted
const TITLE_PREFIX = "Tempo Set ";

const $ = id => document.getElementById(id);
const state = { plan: [], save: null };        // save: { playlistId, next, title }

function fmtLength(s) {
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}

function setStatus(text, isError = false) {
  $("exportStatus").textContent = text;
  $("exportStatus").className = isError ? "error" : "muted";
}

/** Plan a set of at least `minutes`, following the same rules as Live DJ. */
export function planSet(lib, minutes, target, rng = Math.random) {
  const byId = new Map(lib.songs.map(s => [s.id, s]));
  const pairs = pairMap(lib.pairs);
  const session = { played: new Set(), dropped: new Set(), bad: new Set() };
  const recent = [];
  const plan = [];
  let total = 0, prev = null;

  // With a target, open near it; otherwise anywhere.
  if (target) {
    const near = lib.songs.filter(s => tempoDistance(s.bpm, target) <= 0.04);
    if (near.length) prev = near[Math.floor(rng() * near.length)];
  }
  if (prev) {
    plan.push({ song: prev, window: null, aim: null, pair: false, gap: 0 });
    session.played.add(prev.id); recent.push(normArtist(prev.artist)); total += prev.duration || 240;
  }
  // Keep going past the length if the last song starts a Back to Back pair.
  while (total < minutes * 60 || (prev && pairs.has(prev.id) && !session.played.has(pairs.get(prev.id)) &&
         byId.has(pairs.get(prev.id)))) {
    const p = pickNext(lib.songs, prev, { ...session, recent, pairs, byId, target, rng });
    if (!p) break;
    plan.push(p);
    session.played.add(p.song.id);
    recent.push(normArtist(p.song.artist));
    total += p.song.duration || 240;
    prev = p.song;
  }
  return plan;
}

function setTitle(plan, target) {
  const day = new Date().toLocaleDateString("en-CA");          // 2026-11-30
  let bpm = target;
  if (!bpm) {
    const sorted = plan.map(p => p.song.bpm).sort((a, b) => a - b);
    bpm = sorted[Math.floor(sorted.length / 2)];
  }
  return `${TITLE_PREFIX}${day} ${Math.round(bpm)} BPM`;
}

function describe(plan) {
  const secs = plan.reduce((t, p) => t + (p.song.duration || 240), 0);
  const bpms = plan.map(p => p.song.bpm);
  return `${MARKER} ${plan.length} songs, ${fmtLength(secs)}, ${Math.round(Math.min(...bpms))} to ` +
    `${Math.round(Math.max(...bpms))} BPM.`;
}

function render(target) {
  const ol = $("setList");
  ol.replaceChildren();
  for (const p of state.plan) {
    const li = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = `${p.song.artist} · ${p.song.title}`;
    const meta = document.createElement("span");
    meta.className = "muted";
    meta.textContent = ` ${bpmLabel(p.song)} BPM${p.pair ? ", Back to Back" : ""}`;
    li.append(name, meta);
    if (p.pair) li.className = "pair";
    ol.append(li);
  }
  if (!state.plan.length) return;
  const units = 50 + 50 * state.plan.length;
  $("setSummary").textContent = `${setTitle(state.plan, target)}: ${describe(state.plan).slice(MARKER.length + 1)} ` +
    `Saving uses about ${units.toLocaleString()} of the 10,000 daily quota units.`;
}

// ------------------------------------------------------------------ YouTube Data API

class ApiError extends Error {
  constructor(message, kind) { super(message); this.kind = kind; }
}

async function api(method, path, body) {
  const token = window.ytmAccessToken;
  if (!token) throw new ApiError("Sign in with Google first (top right).", "auth");
  for (let attempt = 0; ; attempt++) {
    const r = await fetch(API + path, {
      method,
      headers: { Authorization: "Bearer " + token, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 204) return null;
    const data = await r.json().catch(() => ({}));
    if (r.ok) return data;
    const reason = data.error && data.error.errors && data.error.errors[0] && data.error.errors[0].reason;
    const msg = (data.error && data.error.message) || `HTTP ${r.status}`;
    if (r.status === 401) throw new ApiError("Google sign in expired. Sign out, sign in again, then press Continue saving.", "auth");
    if (reason === "quotaExceeded" || reason === "dailyLimitExceeded") {
      throw new ApiError("Today's YouTube quota is used up. It resets at 2 AM Chicago time; press Continue saving after that.", "quota");
    }
    // Rapid playlist inserts sometimes fail with 409 or 5xx; wait and try again.
    if ((r.status === 409 || r.status >= 500) && attempt < 4) {
      await new Promise(res => setTimeout(res, 1000 * 2 ** attempt));
      continue;
    }
    throw new ApiError(msg, "other");
  }
}

async function deleteOldSets(keepId) {
  let token = "", removed = 0;
  const old = [];
  do {
    const page = await api("GET", `playlists?part=snippet&mine=true&maxResults=50${token ? "&pageToken=" + token : ""}`);
    for (const p of page.items || []) {
      const s = p.snippet || {};
      if (p.id !== keepId && (s.title || "").startsWith(TITLE_PREFIX) && (s.description || "").startsWith(MARKER)) {
        old.push(p.id);
      }
    }
    token = page.nextPageToken || "";
  } while (token);
  for (const id of old) {
    await api("DELETE", `playlists?id=${encodeURIComponent(id)}`);
    removed++;
  }
  return removed;
}

async function save(target) {
  const btns = ["saveSet", "planSet"].map($);
  btns.forEach(b => { b.disabled = true; });
  try {
    if (!state.save) {
      const title = setTitle(state.plan, target);
      setStatus(`Creating playlist "${title}"...`);
      const pl = await api("POST", "playlists?part=snippet,status", {
        snippet: { title, description: describe(state.plan) },
        status: { privacyStatus: "private" },
      });
      state.save = { playlistId: pl.id, next: 0, title };
    }
    const s = state.save;
    while (s.next < state.plan.length) {
      setStatus(`Adding songs: ${s.next + 1} of ${state.plan.length}...`);
      await api("POST", "playlistItems?part=snippet", {
        snippet: { playlistId: s.playlistId, resourceId: { kind: "youtube#video", videoId: state.plan[s.next].song.id } },
      });
      s.next++;
    }
    let removed = 0;
    if ($("deleteOld").checked) {
      setStatus("Deleting older Tempo Sets...");
      removed = await deleteOldSets(s.playlistId);
    }
    const url = `https://music.youtube.com/playlist?list=${s.playlistId}`;
    $("setLink").href = url;
    $("setLink").hidden = false;
    setStatus(`Saved "${s.title}" with ${state.plan.length} songs` +
      (removed ? `; deleted ${removed} older Tempo Set${removed > 1 ? "s" : ""}.` : "."));
    state.save = null;
    $("saveSet").textContent = "Save as playlist";
  } catch (e) {
    const s = state.save;
    if (s) {
      setStatus(`${e.message} Saved ${s.next} of ${state.plan.length} songs so far.`, true);
      $("saveSet").textContent = "Continue saving";
    } else {
      setStatus(e.message, true);
    }
  } finally {
    btns.forEach(b => { b.disabled = false; });
  }
}

/** Wire up the Export card. getLib returns the loaded library; getTarget the target tempo (0 = none). */
export function initExport(getLib, getTarget) {
  $("planSet").addEventListener("click", () => {
    const lib = getLib();
    if (!lib) return setStatus("Load your library.json first.", true);
    state.save = null;      // an unfinished playlist stays as it is; the new plan gets its own
    $("saveSet").textContent = "Save as playlist";
    $("setLink").hidden = true;
    state.plan = planSet(lib, Number($("setLength").value), getTarget());
    render(getTarget());
    $("saveSet").disabled = state.plan.length === 0;
    setStatus(state.plan.length ? "Planned. Plan again to reshuffle, or save it." : "No songs to plan.");
  });
  $("saveSet").addEventListener("click", () => state.plan.length && save(getTarget()));
}
