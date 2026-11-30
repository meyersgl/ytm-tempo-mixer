// Song picking rules (see CLAUDE.md). Each pick is random among the songs that pass every rule.
// 1 Back to Back partner first. 2 tempo window 4%, then 8%, then 12%. 3 half and double time match.
// 4 optional target tempo, picks drift toward it. 5 and 6 no artist within the last 10 songs.
// Feel: energy and acousticness close to the song playing now (keeps calypso away from post punk).
// 6 no repeats in a session. 7 early skips drop out. 8 only songs with a tempo (library.json has no others).

export const WINDOWS = [0.04, 0.08, 0.12];
export const ARTIST_GAP = 10;
export const TARGET_STEP = 0.03;     // how far each pick may move toward the target tempo
export const UP_NEXT = 3;
// Feel match: energy and acousticness (0 to 1, from ReccoBeats) within this much of the song playing now.
// Tried strict first, then looser; only dropped when nothing fits even the widest tempo window.
export const FEEL_LIMITS = [0.15, 0.25];

// A song with no feel data counts as this far away: it passes the looser limit but never the strict one.
const UNKNOWN_FEEL = 0.2;

/** How different two songs feel: the bigger of the energy and acousticness gaps. */
export function feelDistance(a, b) {
  if (a.energy == null || b.energy == null || a.acoustic == null || b.acoustic == null) return UNKNOWN_FEEL;
  return Math.max(Math.abs(a.energy - b.energy), Math.abs(a.acoustic - b.acoustic));
}

// [tempo window, feel limit] in the order tried: 4% strict feel, 4% looser feel, 8% strict, ...
// After that, the closest feel within the tempo window.
const STEPS = WINDOWS.flatMap(w => FEEL_LIMITS.map(f => [w, f]));
const CLOSEST_FEEL = 5;

export function normArtist(a) {
  return (a || "").toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/^the\s+/, "").replace(/[^a-z0-9]+/g, "");
}

// Relative tempo distance, counting half and double time as a match (70 can follow 140).
export function tempoDistance(bpm, ref) {
  return Math.min(...[ref, ref * 2, ref / 2].map(t => Math.abs(bpm - t) / t));
}

// The song's tempo, halved or doubled to sit closest to ref.
export function nearOctave(bpm, ref) {
  return [bpm, bpm * 2, bpm / 2].reduce((best, t) =>
    Math.abs(Math.log(t / ref)) < Math.abs(Math.log(best / ref)) ? t : best);
}

/** Where a song finishes: a song that speeds up or slows down has bpmEnd, the rest end where they start. */
export function endBpm(song) {
  return song.bpmEnd > 0 ? song.bpmEnd : song.bpm;
}

/** Tempo text for the screen and logs: "72 to 102" or "120". */
export function bpmLabel(song) {
  return song.bpmEnd > 0 ? `${song.bpm} to ${song.bpmEnd}` : `${song.bpm}`;
}

/** The tempo the next pick aims at: the current tempo, moved one step toward the target if one is set. */
export function aimTempo(currentBpm, target) {
  if (!target) return currentBpm;
  const t = nearOctave(currentBpm, target);
  if (Math.abs(Math.log(target / t)) <= Math.log(1 + TARGET_STEP)) return target;
  return target > t ? t * (1 + TARGET_STEP) : t / (1 + TARGET_STEP);
}

export function pairMap(pairs) {
  const m = new Map();
  for (const p of pairs || []) if (Array.isArray(p) && p.length === 2) m.set(p[0], p[1]);
  return m;
}

function randomOf(list, rng) {
  return list[Math.floor(rng() * list.length)];
}

/**
 * @param songs   all library songs
 * @param current the song before this pick (null for the first pick)
 * @param ctx     { played, dropped, bad, avoid: Sets of ids; recent: normalized artists, oldest first,
 *                  ending with current; pairs: Map first id -> second id; byId: Map id -> song;
 *                  target: BPM or 0; rng }
 * @returns { song, window, aim, pair, gap } or null when every song has played
 */
export function pickNext(songs, current, ctx) {
  const rng = ctx.rng || Math.random;
  const out = id => ctx.played.has(id) || ctx.dropped.has(id) || ctx.bad.has(id) ||
    (ctx.avoid && ctx.avoid.has(id)) || (current && id === current.id);

  // Rule 1: a Back to Back partner plays next, whatever its tempo or artist.
  if (current && ctx.pairs) {
    const partner = ctx.byId.get(ctx.pairs.get(current.id));
    if (partner && !out(partner.id)) return { song: partner, window: null, aim: endBpm(current), pair: true, gap: 0 };
  }
  // The next song starts where the current one ends.

  const pool = songs.filter(s => !out(s.id));
  if (pool.length === 0) return null;
  if (!current) return { song: randomOf(pool, rng), window: null, aim: null, pair: false, gap: 0 };

  const aim = aimTempo(endBpm(current), ctx.target);
  const recent = ctx.recent && ctx.recent.length ? ctx.recent : [normArtist(current.artist)];
  // Order of giving way: feel loosens within each tempo window, then the tempo window widens,
  // then feel is dropped, and the artist gap only shrinks when nothing fits at all.
  for (const gap of [ARTIST_GAP, 5, 1]) {
    const banned = new Set(recent.slice(-gap));
    const base = pool.filter(s => !banned.has(normArtist(s.artist)));
    for (const [w, feel] of STEPS) {
      const fits = base.filter(s => tempoDistance(s.bpm, aim) <= w && feelDistance(s, current) <= feel);
      if (fits.length) return { song: randomOf(fits, rng), window: w, aim, pair: false, gap, feel };
    }
    // A song unlike anything else (an old calypso record in a rock library): stay as close in feel as possible.
    for (const w of WINDOWS) {
      const fits = base.filter(s => tempoDistance(s.bpm, aim) <= w)
        .sort((a, b) => feelDistance(a, current) - feelDistance(b, current));
      if (fits.length) {
        return { song: randomOf(fits.slice(0, CLOSEST_FEEL), rng), window: w, aim, pair: false, gap, feel: "closest" };
      }
    }
  }
  // Nothing within 12%: never go silent, take one of the closest tempos.
  const lastArtist = recent[recent.length - 1];
  const other = pool.filter(s => normArtist(s.artist) !== lastArtist);
  const closest = [...(other.length ? other : pool)]
    .sort((a, b) => tempoDistance(a.bpm, aim) - tempoDistance(b.bpm, aim));
  return { song: randomOf(closest.slice(0, 5), rng), window: null, aim, pair: false, gap: 1 };
}
