// Stores library.json in IndexedDB on this device, so it only has to be picked once.

const DB_NAME = "ytm-tempo-mixer";
const STORE = "kv";

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function kv(mode, fn) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, mode);
    const req = fn(tx.objectStore(STORE));
    tx.oncomplete = () => resolve(req && req.result);
    tx.onerror = () => reject(tx.error);
  });
}

export function validate(lib) {
  if (!lib || !Array.isArray(lib.songs)) throw new Error("This file has no songs list. Pick builder\\data\\library.json.");
  const songs = lib.songs.filter(s => s && typeof s.id === "string" && Number(s.bpm) > 0);
  if (songs.length === 0) throw new Error("No songs with a tempo were found in this file.");
  return {
    version: lib.version || 1,
    generated: lib.generated || "",
    songs: songs.map(s => ({
      ...s, bpm: Number(s.bpm), bpmEnd: Number(s.bpmEnd) > 0 ? Number(s.bpmEnd) : undefined,
      duration: Number(s.duration) || 0,
    })),
    pairs: Array.isArray(lib.pairs) ? lib.pairs : [],
  };
}

export async function loadFromFile(file) {
  const lib = validate(JSON.parse(await file.text()));
  await kv("readwrite", store => store.put(lib, "library"));
  return lib;
}

export async function loadSaved() {
  try {
    const lib = await kv("readonly", store => store.get("library"));
    return lib ? validate(lib) : null;
  } catch {
    return null;
  }
}
