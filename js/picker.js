// Song picking rules. Each pick is random among the songs that pass every rule.
// Phase 3: tempo window (4%, then 8%, then 12%), half and double time, no repeats in a session,
// no artist twice in a row, songs skipped early drop out. Phase 4 adds pairs, artist gap, target tempo.

export const WINDOWS = [0.04, 0.08, 0.12];

export function normArtist(a) {
  return (a || "").toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/^the\s+/, "").replace(/[^a-z0-9]+/g, "");
}

// Relative tempo distance, counting half and double time as a match (70 can follow 140).
export function tempoDistance(bpm, currentBpm) {
  return Math.min(...[currentBpm, currentBpm * 2, currentBpm / 2].map(t => Math.abs(bpm - t) / t));
}

function randomOf(list, rng) {
  return list[Math.floor(rng() * list.length)];
}

/**
 * @param songs   all library songs
 * @param current the song playing now (null for the first pick)
 * @param session { played:Set, dropped:Set, bad:Set }
 * @param avoid   extra song ids to leave out (for example the songs already shown in Up next)
 * @returns { song, window } or null when every song has played
 */
export function pickNext(songs, current, session, avoid = new Set(), rng = Math.random) {
  const pool = songs.filter(s =>
    !session.played.has(s.id) && !session.dropped.has(s.id) && !session.bad.has(s.id) &&
    !avoid.has(s.id) && (!current || s.id !== current.id));
  if (pool.length === 0) return null;
  if (!current) return { song: randomOf(pool, rng), window: null };

  const otherArtist = pool.filter(s => normArtist(s.artist) !== normArtist(current.artist));
  const base = otherArtist.length ? otherArtist : pool;
  for (const w of WINDOWS) {
    const fits = base.filter(s => tempoDistance(s.bpm, current.bpm) <= w);
    if (fits.length) return { song: randomOf(fits, rng), window: w };
  }
  // Nothing within 12%: never go silent, take one of the closest tempos.
  const closest = [...base].sort((a, b) => tempoDistance(a.bpm, current.bpm) - tempoDistance(b.bpm, current.bpm));
  return { song: randomOf(closest.slice(0, 5), rng), window: null };
}
