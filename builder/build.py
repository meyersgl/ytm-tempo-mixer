"""YTM Tempo Mixer library builder.

Runs on Gregory's PC. Reads liked songs from the YouTube Data API v3, finds each song's tempo
(Deezer, then ReccoBeats, then manual entry), and exports builder/data/library.json for the web app.

Commands (run from the repo root):
    py builder\\build.py fetch            pull liked songs (about 1 quota unit per 50 songs)
    py builder\\build.py pairs            read the Back to Back playlist
    py builder\\build.py tempo            look up tempos, import/rewrite needs_tempo.csv
    py builder\\build.py swap [--max N]   swap music videos for album versions (100 units per search)
    py builder\\build.py report           coverage report and 20 random spot checks
    py builder\\build.py export           write library.json
    py builder\\build.py all              fetch, pairs, tempo, report, export (no swap)
"""

import argparse
import csv
import json
import random
import re
import sqlite3
import statistics
import sys
import time
import unicodedata
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DB_PATH = DATA / "library.db"
NEEDS_CSV = DATA / "needs_tempo.csv"
REVIEW_CSV = DATA / "tempo_review.csv"      # Deezer and ReccoBeats disagree; Gregory types the right BPM
SPOT_CSV = DATA / "spot_check.csv"
UPLOADS_CSV = DATA / "uploads_check.csv"
LIBRARY_JSON = DATA / "library.json"
CLIENT_SECRET = HERE / "client_secret.json"
TOKEN = HERE / "token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.readonly"]
NO_LOGIN = False      # set by --no-login: unattended runs exit instead of opening a browser

DEEZER = "https://api.deezer.com"
RECCO = "https://api.reccobeats.com/v1"
HTTP = requests.Session()
HTTP.headers["User-Agent"] = "ytm-tempo-mixer-builder/1.0"

MUSIC_CATEGORY = "10"
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
# Channels pick their own category, so lessons, interviews and podcasts are often "Music" too.
# A video counts as a song only if it is album audio, one of Gregory's uploads, or Deezer recognized it.
IS_SONG = "(is_topic = 1 OR channel = 'Music Library Uploads' OR COALESCE(match, 'none') <> 'none')"


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    video_id       TEXT PRIMARY KEY,   -- the liked (or Back to Back) video
    origin         TEXT NOT NULL,      -- liked | pair
    liked_order    INTEGER,
    yt_title       TEXT,
    channel        TEXT,
    channel_id     TEXT,
    category_id    TEXT,
    duration_s     INTEGER,
    is_topic       INTEGER,
    artist         TEXT,
    title          TEXT,
    play_video_id  TEXT,               -- album version after swap, else video_id
    play_duration_s INTEGER,
    swap_status    TEXT,               -- NULL | swapped | none_found
    deezer_id      INTEGER,
    deezer_duration_s INTEGER,
    isrc           TEXT,
    match          TEXT,               -- high | medium | low | none
    tempo_checked  TEXT,               -- when the lookup last ran
    fetched_at     TEXT
);
CREATE TABLE IF NOT EXISTS tempos (
    video_id   TEXT NOT NULL,
    source     TEXT NOT NULL,          -- deezer | reccobeats | manual
    bpm        REAL NOT NULL,
    confidence TEXT,
    PRIMARY KEY (video_id, source)
);
CREATE TABLE IF NOT EXISTS tempo_ends (
    video_id TEXT PRIMARY KEY,         -- songs that change tempo: the manual bpm is the start, this is the end
    bpm_end  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pairs (
    position        INTEGER PRIMARY KEY,
    first_video_id  TEXT NOT NULL,
    second_video_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playable (
    video_id   TEXT PRIMARY KEY,       -- a play_video_id
    ok         INTEGER NOT NULL,       -- 1 = public, embeddable, not blocked in the US
    reason     TEXT,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS features (     -- ReccoBeats audio features, 0 to 1 (the feel of a song)
    video_id     TEXT PRIMARY KEY,
    energy       REAL,
    acousticness REAL,
    danceability REAL,
    valence      REAL                  -- how happy it sounds
);
CREATE TABLE IF NOT EXISTS http_cache (
    url        TEXT PRIMARY KEY,
    body       TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


def db():
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(songs)")}
    if "artist_manual" not in cols:      # artist typed or confirmed by Gregory in uploads_check.csv
        con.execute("ALTER TABLE songs ADD COLUMN artist_manual TEXT")
    if "excluded" not in cols:           # 1 = Gregory removed it from a review file; never plays
        con.execute("ALTER TABLE songs ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0")
    return con


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- YouTube

def youtube():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            # Testing mode apps get refresh tokens that expire after 7 days.
            print("Saved Google sign in expired. Opening the browser to sign in again.")
            creds = None
    if not creds or not creds.valid:
        if NO_LOGIN:
            sys.exit("SIGN_IN_NEEDED: Google sign in expired. Run any builder command by hand once to sign in.")
        if not CLIENT_SECRET.exists():
            sys.exit(f"Missing {CLIENT_SECRET}. Download the Desktop OAuth client JSON there.")
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent")
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


ISO_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def iso_seconds(text):
    m = ISO_DUR.fullmatch(text or "")
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def upsert_video(con, item, origin, order=None):
    sn, cd = item["snippet"], item.get("contentDetails", {})
    channel = sn.get("channelTitle", "")
    is_topic = channel.endswith(" - Topic")
    artist, title = split_artist_title(sn.get("title", ""), channel, is_topic)
    dur = iso_seconds(cd.get("duration"))
    con.execute(
        """INSERT INTO songs (video_id, origin, liked_order, yt_title, channel, channel_id, category_id,
                              duration_s, is_topic, artist, title, play_video_id, play_duration_s, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(video_id) DO UPDATE SET
               origin = CASE WHEN songs.origin = 'liked' THEN 'liked' ELSE excluded.origin END,
               liked_order = COALESCE(excluded.liked_order, songs.liked_order),
               yt_title = excluded.yt_title, channel = excluded.channel, channel_id = excluded.channel_id,
               category_id = excluded.category_id, duration_s = excluded.duration_s,
               is_topic = excluded.is_topic, title = excluded.title,
               artist = CASE WHEN songs.artist_manual IS NOT NULL THEN songs.artist_manual
                             WHEN excluded.artist = '' AND COALESCE(songs.artist, '') NOT IN ('', 'Music Library Uploads')
                             THEN songs.artist ELSE excluded.artist END,
               fetched_at = excluded.fetched_at""",
        (item["id"], origin, order, sn.get("title"), channel, sn.get("channelId"), sn.get("categoryId"),
         dur, int(is_topic), artist, title, item["id"], dur, now()),
    )


def cmd_fetch(args):
    # videos.list?myRating=like stops at about 1,000 results, so read the Liked videos playlist ("LL")
    # for the full list of IDs, then get details 50 at a time.
    yt, con = youtube(), db()
    ids, token, units = [], None, 0
    while True:
        resp = yt.playlistItems().list(part="contentDetails", playlistId="LL", maxResults=50,
                                       pageToken=token).execute()
        units += 1
        ids += [it["contentDetails"]["videoId"] for it in resp.get("items", [])]
        token = resp.get("nextPageToken")
        if not token or not resp.get("items"):
            break
    ids = list(dict.fromkeys(ids))
    print(f"Liked videos playlist: {len(ids)} videos. Getting details...")
    con.execute("UPDATE songs SET liked_order = NULL, origin = 'pair' WHERE origin = 'liked'")
    found = 0
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        resp = yt.videos().list(part="snippet,contentDetails", id=",".join(chunk)).execute()
        units += 1
        by_id = {it["id"]: it for it in resp.get("items", [])}
        for order, vid in enumerate(chunk, start=i):
            if vid in by_id:
                upsert_video(con, by_id[vid], "liked", order)
                con.execute("UPDATE songs SET origin='liked' WHERE video_id=?", (vid,))
                found += 1
        con.commit()
        if (i // 50) % 10 == 9:
            print(f"  {min(i + 50, len(ids))}/{len(ids)}")
    # Songs no longer liked and not in a pair drop out.
    con.execute("""DELETE FROM songs WHERE origin='pair' AND video_id NOT IN
                   (SELECT first_video_id FROM pairs UNION SELECT second_video_id FROM pairs)""")
    con.commit()
    music = con.execute("SELECT COUNT(*) FROM songs WHERE origin='liked' AND category_id=?",
                        (MUSIC_CATEGORY,)).fetchone()[0]
    print(f"Fetched {found} liked videos ({len(ids) - found} deleted or private). {music} are in the Music "
          f"category. Quota used: {units} units.")


def cmd_pairs(args):
    yt, con = youtube(), db()
    name = args.playlist.casefold()
    playlists, token = [], None
    while True:
        resp = yt.playlists().list(part="snippet", mine=True, maxResults=50, pageToken=token).execute()
        playlists += resp.get("items", [])
        token = resp.get("nextPageToken")
        if not token:
            break
    match = [p for p in playlists if p["snippet"]["title"].casefold() == name]
    if not match:
        titles = ", ".join(sorted(p["snippet"]["title"] for p in playlists)) or "(none)"
        sys.exit(f'No playlist named "{args.playlist}". Your playlists: {titles}')
    pl_id = match[0]["id"]
    ids, token = [], None
    while True:
        resp = yt.playlistItems().list(part="contentDetails", playlistId=pl_id, maxResults=50,
                                       pageToken=token).execute()
        ids += [it["contentDetails"]["videoId"] for it in resp.get("items", [])]
        token = resp.get("nextPageToken")
        if not token:
            break
    # Make sure every pair song is in the songs table, even if it is not liked.
    known = {r[0] for r in con.execute("SELECT video_id FROM songs")}
    missing = [v for v in dict.fromkeys(ids) if v not in known]
    for i in range(0, len(missing), 50):
        resp = yt.videos().list(part="snippet,contentDetails", id=",".join(missing[i:i + 50])).execute()
        for item in resp.get("items", []):
            upsert_video(con, item, "pair")
    con.execute("DELETE FROM pairs")
    for pos in range(0, len(ids) - 1, 2):
        con.execute("INSERT INTO pairs VALUES (?,?,?)", (pos // 2, ids[pos], ids[pos + 1]))
    con.commit()
    odd = " The last song has no partner and was skipped." if len(ids) % 2 else ""
    print(f'"{match[0]["snippet"]["title"]}": {len(ids)} songs, {len(ids) // 2} pairs, '
          f"{len(missing)} not in your likes added.{odd}")


# ---------------------------------------------------------------- artist and title

TAG_WORDS = (r"official|video|audio|lyric|lyrics|visuali[sz]er|\bhd\b|\b4k\b|\bhq\b|\bmv\b|clip|"
             r"explicit|remaster(?:ed)?|music video|performance video|color coded")
TAG_RE = re.compile(r"\s*[\(\[\{][^\)\]\}]*(?:" + TAG_WORDS + r")[^\)\]\}]*[\)\]\}]", re.I)
FEAT_RE = re.compile(r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s+[^\)\]]*[\)\]]?", re.I)
DASH_RE = re.compile(r"\s+[-–—]\s+")


def clean_title(t):
    t = TAG_RE.sub("", t)
    t = re.split(r"\s+[|/]{1,2}\s+", t)[0]
    return re.sub(r"\s+", " ", t).strip(" -\"'")


def clean_channel(c):
    c = re.sub(r" - Topic$", "", c)
    c = re.sub(r"\s*(VEVO|Official|Music)$", "", c, flags=re.I)
    return c.strip()


UPLOADS = "Music Library Uploads"     # private songs Gregory uploaded; the API gives no artist


def split_artist_title(yt_title, channel, is_topic):
    if channel == UPLOADS:
        return "", clean_title(yt_title)
    if is_topic:
        return clean_channel(channel), clean_title(yt_title)
    parts = DASH_RE.split(yt_title, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), clean_title(parts[1])
    return clean_channel(channel), clean_title(yt_title)


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def same_artist(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a in b or b in a or a.replace(" ", "") == b.replace(" ", ""):
        return True
    ta, tb = set(a.split()), set(b.split())
    return len(ta & tb) / max(1, min(len(ta), len(tb))) >= 0.5


def exact_title(a, b):
    """Same song name after removing tags and featured artists; a live, acoustic or remix version differs."""
    return norm(FEAT_RE.sub("", clean_title(a))) == norm(FEAT_RE.sub("", clean_title(b)))


def same_title(a, b):
    a, b = norm(FEAT_RE.sub("", a)), norm(FEAT_RE.sub("", b))
    return bool(a and b) and (a == b or a in b or b in a)


# ---------------------------------------------------------------- HTTP with cache

def get_json(con, url, cache=True):
    if cache:
        row = con.execute("SELECT body FROM http_cache WHERE url=?", (url,)).fetchone()
        if row:
            return json.loads(row[0])
    for attempt in range(6):
        try:
            r = HTTP.get(url, timeout=20)
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "5") or 5)
            time.sleep(min(wait, 60))
            continue
        if r.status_code in (400, 404):
            body = {"error": {"code": r.status_code}}
            break
        if r.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        r.raise_for_status()
        body = r.json()
        err = body.get("error") if isinstance(body, dict) else None
        if err and err.get("code") == 4:       # Deezer: quota limit exceeded
            time.sleep(5)
            continue
        break
    else:
        raise RuntimeError(f"Gave up on {url}")
    if url.startswith(DEEZER):
        time.sleep(0.12)                        # stay under Deezer's request rate
    if cache:
        con.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?)", (url, json.dumps(body), now()))
    return body


# ---------------------------------------------------------------- tempo lookup

COVER_RE = re.compile(r"karaoke|tribute|backing track|string quartet|lullaby|cover|players|"
                      r"made famous|in the style of|instrumental|piano|orchestra|8.?bit", re.I)
_LIB_ARTISTS = None


def upload_score(con, track):
    global _LIB_ARTISTS
    if _LIB_ARTISTS is None:
        _LIB_ARTISTS = {norm(r[0]) for r in con.execute(
            "SELECT artist FROM songs WHERE artist <> '' AND channel <> ?", (UPLOADS,))}
    name = track["artist"]["name"]
    return (norm(name) in _LIB_ARTISTS, not COVER_RE.search(name), track.get("rank", 0))


def deezer_find(con, artist, title, duration):
    """Return (track, match) for the best Deezer result, or (None, 'none')."""
    from urllib.parse import quote
    bare = FEAT_RE.sub("", title)
    if artist:
        queries = [f'artist:"{artist}" track:"{bare}"', f"{artist} {bare}"]
    else:
        # Upload with no artist: the audio file is the album track, so require a near exact length.
        queries = [f'track:"{bare}"', bare]
    best = None
    for q in queries:
        res = get_json(con, f"{DEEZER}/search?q={quote(q)}&limit=50").get("data", [])
        for t in res:
            if not same_title(title, t["title"]):
                continue
            if artist and not same_artist(artist, t["artist"]["name"]):
                continue
            diff = abs(t["duration"] - duration) if duration else 999
            if not artist:
                # Covers and karaoke share a title and length. Prefer artists already in the library,
                # then anything that is not a cover act, then Deezer popularity.
                if diff <= 2:
                    score = upload_score(con, t)
                    if best is None or score > best[2]:
                        best = (t, diff, score)
                continue
            if best is None or diff < best[1]:     # ties keep Deezer's rank order
                best = (t, diff)
        if best and best[1] <= 3:
            break
    if not best:
        return None, "none"
    if not artist:
        if not best[2][1]:          # best guess is a karaoke or cover act: leave the artist unknown
            return None, "none"
        return best[0], "medium"
    diff = best[1]
    return best[0], "high" if diff <= 3 else "medium" if diff <= 15 else "low"


def recco_by_isrc(con, isrcs):
    """Look up tempos for a list of ISRCs. Returns {isrc: median tempo}."""
    out = {}
    for i in range(0, len(isrcs), 20):
        chunk = isrcs[i:i + 20]
        body = get_json(con, f"{RECCO}/audio-features?ids={','.join(chunk)}")
        found = {}
        for row in body.get("content", []) if isinstance(body, dict) else []:
            if row.get("isrc") and row.get("tempo"):
                found.setdefault(row["isrc"].upper(), []).append(row["tempo"])
        for isrc, temps in found.items():
            out[isrc] = round(statistics.median(temps), 1)
    return out


def recco_by_search(con, artist, title, duration):
    feats = recco_search_features(con, artist, title, duration)
    return round(feats["tempo"], 1) if feats else None


FEEL = ("energy", "acousticness", "danceability", "valence")


def update_features(con):
    """Store the feel of each song from ReccoBeats (the same calls that gave the tempo, so mostly cached)."""
    rows = con.execute("SELECT video_id, isrc, match, artist, title, play_duration_s FROM songs "
                       "WHERE category_id=? AND video_id NOT IN (SELECT video_id FROM features)",
                       (MUSIC_CATEGORY,)).fetchall()
    # Same ids, order and batches as the tempo lookup, so these calls come from the cache.
    isrcs = sorted({r[0] for r in con.execute(
        "SELECT isrc FROM songs WHERE isrc IS NOT NULL AND category_id=?", (MUSIC_CATEGORY,))})
    by_isrc = {}
    for i in range(0, len(isrcs), 20):
        body = get_json(con, f"{RECCO}/audio-features?ids={','.join(isrcs[i:i + 20])}")
        for c in body.get("content", []) if isinstance(body, dict) else []:
            if c.get("isrc"):
                by_isrc.setdefault(c["isrc"].upper(), []).append(c)
    added = 0
    for r in rows:
        found = by_isrc.get((r["isrc"] or "").upper())
        if not found and r["match"] == "none":
            one = recco_search_features(con, r["artist"], r["title"], r["play_duration_s"])
            found = [one] if one else None
        if not found:
            continue
        vals = [round(statistics.mean(c[k] for c in found if c.get(k) is not None), 3)
                if any(c.get(k) is not None for c in found) else None for k in FEEL]
        con.execute("INSERT OR REPLACE INTO features VALUES (?,?,?,?,?)", (r["video_id"], *vals))
        added += 1
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM features").fetchone()[0]
    print(f"Feel (energy, acousticness, danceability, valence): {added} new, {total} songs in all.")


def cmd_features(args):
    update_features(db())


def recco_search_features(con, artist, title, duration):
    """ReccoBeats text search; returns the matched track's audio features (with tempo) or None."""
    from urllib.parse import quote
    text = FEAT_RE.sub("", title or "").strip()
    if not text:
        return None
    body = get_json(con, f"{RECCO}/track/search?searchText={quote(text)}&size=50")
    for t in body.get("content", []) if isinstance(body, dict) else []:
        names = " ".join(a.get("name", "") for a in t.get("artists", []))
        dur = (t.get("durationMs") or 0) / 1000
        artist_ok = same_artist(artist, names) if artist else bool(duration) and abs(dur - duration) <= 2
        if artist_ok and same_title(title, t.get("trackTitle", "")) and \
                (not duration or abs(dur - duration) <= 5):
            feats = get_json(con, f"{RECCO}/track/{t['id']}/audio-features")
            if isinstance(feats, dict) and feats.get("tempo"):
                return feats
    return None


def set_tempo(con, vid, source, bpm, confidence):
    con.execute("INSERT OR REPLACE INTO tempos VALUES (?,?,?,?)", (vid, source, bpm, confidence))


def set_tempo_end(con, vid, end):
    """End tempo for a song that speeds up or slows down (manual only); None clears it."""
    if end is None:
        con.execute("DELETE FROM tempo_ends WHERE video_id=?", (vid,))
    else:
        con.execute("INSERT OR REPLACE INTO tempo_ends VALUES (?,?)", (vid, end))


def tempo_agrees(a, b, tol=0.04):
    return any(abs(a * f - b) <= b * tol for f in (1, 2, 0.5))


def import_manual(con):
    n = 0
    rows_in = []
    for path in (NEEDS_CSV, REVIEW_CSV):
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows_in.extend(csv.DictReader(f))
    if True:
        for raw in rows_in:
            row = {(k or "").strip().lower(): (v or "") for k, v in raw.items()}   # "BPM" or "bpm"
            bpm = row.get("bpm", "").strip()
            if not bpm:
                continue
            # Accepts "136", "136 BPM", "~118 BPM", and a start and end tempo: "72-102", "72 to 102",
            # or a separate bpm_end column (Excel can turn a typed range into a date).
            rng = re.fullmatch(r"~?\s*(\d+(?:\.\d+)?)\s*(?:BPM)?\s*(?:-|–|—|to)\s*(\d+(?:\.\d+)?)\s*(?:BPM)?",
                               bpm, re.I)
            m = re.search(r"\d+(?:\.\d+)?", bpm)
            if not m:
                print(f"  skipped bad BPM {bpm!r} for {row.get('artist')} / {row.get('title')}")
                continue
            value = float(rng.group(1) if rng else m.group())
            end = float(rng.group(2)) if rng else None
            m_end = re.search(r"\d+(?:\.\d+)?", row.get("bpm_end", ""))
            if m_end:
                end = float(m_end.group())
            vid = row.get("video_id", "").strip()
            if not VIDEO_ID_RE.fullmatch(vid):
                # Excel turns IDs that start with "-" into formulas (#NAME?); match on artist and title instead.
                hit = con.execute("SELECT video_id FROM songs WHERE artist=? AND title=? AND excluded=0 "
                                  "ORDER BY liked_order LIMIT 1", (row.get("artist", ""), row.get("title", ""))).fetchone()
                if not hit:
                    print(f"  could not match {row.get('artist')} / {row.get('title')} (video_id {vid!r})")
                    continue
                vid = hit[0]
            if 40 <= value <= 250:
                set_tempo(con, vid, "manual", value, "manual")
                set_tempo_end(con, vid, end if end and 40 <= end <= 250 and abs(end - value) >= 1 else None)
                n += 1
    # A typed BPM applies to every like of the same song (other releases of it).
    names = {}
    for r in con.execute("SELECT video_id, artist, title FROM songs"):
        names.setdefault((norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"])))), []).append(r["video_id"])
    for r in con.execute("""SELECT s.artist, s.title, t.bpm FROM tempos t JOIN songs s ON s.video_id = t.video_id
                            WHERE t.source = 'manual'""").fetchall():
        for vid in names.get((norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"])))), []):
            con.execute("INSERT OR IGNORE INTO tempos VALUES (?,?,?,?)", (vid, "manual", r["bpm"], "manual"))
    for r in con.execute("""SELECT s.artist, s.title, e.bpm_end FROM tempo_ends e
                            JOIN songs s ON s.video_id = e.video_id""").fetchall():
        for vid in names.get((norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"])))), []):
            con.execute("INSERT OR IGNORE INTO tempo_ends VALUES (?,?)", (vid, r["bpm_end"]))
    con.commit()
    return n


def write_needs_csv(con):
    rows = con.execute(
        """SELECT s.video_id, s.artist, s.title FROM songs s
           WHERE s.category_id = ? AND s.excluded = 0 AND """ + IS_SONG + """
             AND NOT EXISTS (SELECT 1 FROM tempos t WHERE t.video_id = s.video_id)
           ORDER BY s.artist COLLATE NOCASE, s.title COLLATE NOCASE""", (MUSIC_CATEGORY,)).fetchall()
    try:
        f = NEEDS_CSV.open("w", encoding="utf-8-sig", newline="")
    except PermissionError:
        print(f"  {NEEDS_CSV.name} is open in Excel, so it was not rewritten. Close it and rerun tempo.")
        return -1
    with f:
        w = csv.writer(f)
        w.writerow(["video_id", "artist", "title", "link", "bpm"])
        # A song counts as done if any of its duplicate likes already has a tempo.
        seen = {(norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"]))))
                for r in con.execute("SELECT artist, title FROM songs s WHERE EXISTS "
                                     "(SELECT 1 FROM tempos t WHERE t.video_id = s.video_id)")}
        done = len(seen)
        for r in rows:
            key = (norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"]))))
            if key in seen:         # same song liked twice: one BPM row is enough
                continue
            seen.add(key)
            w.writerow([r["video_id"], r["artist"], r["title"],
                        f"https://music.youtube.com/watch?v={r['video_id']}", ""])
    return len(seen) - done


def write_review_csv(con):
    """List songs where Deezer and ReccoBeats disagree (not even at half or double time) and no manual BPM
    exists. Rebuilt from the database each run, so rows leave the file once a manual BPM is imported."""
    t = {}
    for r in con.execute("SELECT video_id, source, bpm FROM tempos"):
        t.setdefault(r["video_id"], {})[r["source"]] = r["bpm"]
    rows = []
    for s in con.execute(f"SELECT video_id, artist, title FROM songs WHERE category_id=? AND excluded=0 AND {IS_SONG} "
                         "ORDER BY artist COLLATE NOCASE, title COLLATE NOCASE", (MUSIC_CATEGORY,)):
        x = t.get(s["video_id"], {})
        if "manual" in x or not x.get("deezer") or not x.get("reccobeats"):
            continue
        if not tempo_agrees(x["deezer"], x["reccobeats"], 0.06):
            rows.append((s, x))
    try:
        f = REVIEW_CSV.open("w", encoding="utf-8-sig", newline="")
    except PermissionError:
        print(f"  {REVIEW_CSV.name} is open in Excel, so it was not rewritten. Close it and rerun tempo.")
        return -1
    with f:
        w = csv.writer(f)
        w.writerow(["video_id", "artist", "title", "link", "deezer_bpm", "reccobeats_bpm", "bpm"])
        for s, x in rows:
            w.writerow([s["video_id"], s["artist"], s["title"], f"https://music.youtube.com/watch?v={s['video_id']}",
                        x["deezer"], x["reccobeats"], ""])
    return len(rows)


def import_upload_artists(con):
    """Read artists Gregory typed in uploads_check.csv; a changed artist redoes that song's lookups."""
    if not UPLOADS_CSV.exists():
        return 0
    with UPLOADS_CSV.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # Rows Gregory deleted from the file are songs he does not want.
    listed = {r["video_id"] for r in rows}
    gone = [vid for vid in uploads_review_ids(con) if vid not in listed]
    if any(not VIDEO_ID_RE.fullmatch(v or "") for v in listed):
        print(f"  Excel changed some video IDs in {UPLOADS_CSV.name}, so no rows were treated as deleted.")
    elif len(gone) > 10:
        print(f"  {len(gone)} rows missing from {UPLOADS_CSV.name}; that looks like an old file, so none were excluded.")
    else:
        for vid in gone:
            con.execute("UPDATE songs SET excluded=1 WHERE video_id=?", (vid,))
        if gone:
            print(f"  Excluded {len(gone)} uploads you deleted from {UPLOADS_CSV.name}.")
    n = 0
    for row in rows:
            typed = (row.get("correct_artist") or "").strip()
            guessed = (row.get("guessed_artist") or "").strip()
            if not typed:
                if guessed:     # left blank: the guess is right, so lock it in
                    con.execute("UPDATE songs SET artist_manual=? WHERE video_id=? AND artist=?",
                                (guessed, row["video_id"], guessed))
                continue
            cur = con.execute("SELECT artist, artist_manual FROM songs WHERE video_id=?", (row["video_id"],)).fetchone()
            if not cur or cur["artist_manual"] == typed:
                continue
            con.execute("DELETE FROM tempos WHERE video_id=? AND source<>'manual'", (row["video_id"],))
            con.execute("""UPDATE songs SET artist=?, artist_manual=?, deezer_id=NULL, deezer_duration_s=NULL,
                           isrc=NULL, match=NULL, tempo_checked=NULL, swap_status=NULL,
                           play_video_id=video_id, play_duration_s=duration_s WHERE video_id=?""",
                        (typed, typed, row["video_id"]))
            n += 1
    con.commit()
    return n


UPLOADS_REVIEW_SQL = """SELECT u.video_id, u.title, u.artist FROM songs u
    WHERE u.channel = ? AND u.artist_manual IS NULL AND u.excluded = 0 AND (u.artist = '' OR lower(u.artist) NOT IN
          (SELECT lower(artist) FROM songs WHERE channel <> ? AND artist <> ''))
    ORDER BY u.artist = '' DESC, u.title COLLATE NOCASE"""


def uploads_review_ids(con):
    return [r[0] for r in con.execute(UPLOADS_REVIEW_SQL, (UPLOADS, UPLOADS))]


def write_uploads_csv(con):
    """Uploads whose artist is unknown or not elsewhere in the library, for Gregory to check."""
    rows = con.execute(UPLOADS_REVIEW_SQL, (UPLOADS, UPLOADS)).fetchall()
    try:
        f = UPLOADS_CSV.open("w", encoding="utf-8-sig", newline="")
    except PermissionError:
        print(f"  {UPLOADS_CSV.name} is open in Excel, so it was not rewritten.")
        return -1
    with f:
        w = csv.writer(f)
        w.writerow(["video_id", "title", "guessed_artist", "correct_artist", "link"])
        for r in rows:
            w.writerow([r["video_id"], r["title"], r["artist"], "",
                        f"https://music.youtube.com/watch?v={r['video_id']}"])
    return len(rows)


def cmd_tempo(args):
    con = db()
    fixed = import_upload_artists(con)
    if fixed:
        print(f"Imported {fixed} artists from {UPLOADS_CSV.name}.")
    manual = import_manual(con)
    if manual:
        print(f"Imported {manual} manual BPMs from {NEEDS_CSV.name}.")
    where = "category_id = ?" + ("" if args.recheck else " AND tempo_checked IS NULL")
    songs = con.execute(f"SELECT * FROM songs WHERE {where} ORDER BY liked_order", (MUSIC_CATEGORY,)).fetchall()
    print(f"Looking up {len(songs)} songs on Deezer...")
    for n, s in enumerate(songs, 1):
        track, match = deezer_find(con, s["artist"], s["title"], s["play_duration_s"])
        if track:
            detail = get_json(con, f"{DEEZER}/track/{track['id']}")
            isrc = (detail.get("isrc") or track.get("isrc") or "").upper() or None
            con.execute("UPDATE songs SET deezer_id=?, deezer_duration_s=?, isrc=?, match=? WHERE video_id=?",
                        (track["id"], track["duration"], isrc, match, s["video_id"]))
            if not s["artist"]:
                con.execute("UPDATE songs SET artist=? WHERE video_id=?", (track["artist"]["name"], s["video_id"]))
            if detail.get("bpm"):
                set_tempo(con, s["video_id"], "deezer", round(float(detail["bpm"]), 1), match)
        else:
            con.execute("UPDATE songs SET match='none' WHERE video_id=?", (s["video_id"],))
        con.execute("UPDATE songs SET tempo_checked=? WHERE video_id=?", (now(), s["video_id"]))
        if n % 25 == 0:
            con.commit()
            print(f"  {n}/{len(songs)}")
    con.commit()

    # ReccoBeats for every song with an ISRC: fills gaps and cross checks Deezer.
    rows = con.execute("SELECT video_id, isrc, match FROM songs WHERE isrc IS NOT NULL AND category_id=?",
                       (MUSIC_CATEGORY,)).fetchall()
    print(f"Checking {len(rows)} ISRCs on ReccoBeats...")
    tempos = recco_by_isrc(con, sorted({r["isrc"] for r in rows}))
    for r in rows:
        if r["isrc"] in tempos:
            set_tempo(con, r["video_id"], "reccobeats", tempos[r["isrc"]], r["match"])
    con.commit()

    # ReccoBeats text search for songs Deezer could not match.
    left = con.execute(
        """SELECT * FROM songs s WHERE category_id=? AND match='none'
           AND NOT EXISTS (SELECT 1 FROM tempos t WHERE t.video_id=s.video_id)""", (MUSIC_CATEGORY,)).fetchall()
    print(f"Searching ReccoBeats for {len(left)} songs Deezer did not match...")
    for s in left:
        bpm = recco_by_search(con, s["artist"], s["title"], s["play_duration_s"])
        if bpm:
            set_tempo(con, s["video_id"], "reccobeats", bpm, "low")
    con.commit()
    update_features(con)

    missing = write_needs_csv(con)
    review = write_uploads_csv(con)
    disputed = write_review_csv(con)
    if disputed > 0:
        print(f"{disputed} songs have tempos that disagree: fill the bpm column in {REVIEW_CSV}. Then rerun tempo.")
    if missing >= 0:
        print(f"Done. {missing} songs still need a tempo: fill the bpm column in {NEEDS_CSV}.")
    if review > 0:
        print(f"{review} uploads need an artist check: fill correct_artist in {UPLOADS_CSV}. Then rerun tempo.")


# ---------------------------------------------------------------- swap music videos

def cmd_swap(args):
    yt, con = youtube(), db()
    todo = swap_queue(con)
    print(f"{len(todo)} songs need a playable album version. Using up to {args.max} searches "
          f"({args.max * 100} quota units).")
    used = swapped = 0
    for s in todo:
        if used >= args.max:
            break
        ok, searched = swap_one(yt, con, s)
        swapped += ok
        used += searched
    print(f"Swapped {swapped}. Searches used: {used} ({used * 100} units). Still to do: {len(swap_queue(con))}.")
    check_playable(yt, con)


def song_key(r):
    return norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"])))


def swap_queue(con):
    """Music videos and private uploads, plus album tracks that cannot play embedded in the US,
    leaving out songs already covered by another playable release of the same song."""
    todo = con.execute(
        """SELECT * FROM songs WHERE category_id=? AND swap_status IS NULL AND artist <> ''
           AND excluded = 0 AND """ + IS_SONG + """
           AND (is_topic = 0 OR play_video_id IN (SELECT video_id FROM playable WHERE ok = 0))
           ORDER BY (channel = ?) DESC, is_topic, liked_order""", (MUSIC_CATEGORY, UPLOADS)).fetchall()
    blocked = {r[0] for r in con.execute("SELECT video_id FROM playable WHERE ok = 0")}
    covered = set()
    for r in con.execute(f"SELECT artist, title, play_video_id, channel, swap_status, is_topic FROM songs "
                         f"WHERE category_id=? AND excluded=0 AND {IS_SONG}", (MUSIC_CATEGORY,)):
        playable_now = r["play_video_id"] not in blocked and (r["channel"] != UPLOADS or r["swap_status"] == "swapped")
        if playable_now and (r["is_topic"] or r["swap_status"] == "swapped"):
            covered.add(song_key(r))
    return [s for s in todo if song_key(s) not in covered]


def swap_one(yt, con, s):
    """Find a playable album version for one song. Returns (swapped 0/1, searches used 0/1)."""
    searched = 0
    # Album versions on "Artist - Topic" channels say "Provided to YouTube by" in the description.
    query = f'{s["artist"]} "{FEAT_RE.sub("", s["title"]).strip()}" "Provided to YouTube"'
    cache_key = "yt-search:" + query
    row = con.execute("SELECT body FROM http_cache WHERE url=?", (cache_key,)).fetchone()
    if row:
        items = json.loads(row[0])
    else:
        resp = yt.search().list(part="snippet", q=query, type="video", videoCategoryId=MUSIC_CATEGORY,
                                maxResults=10).execute()
        searched = 1
        items = resp.get("items", [])
        con.execute("INSERT OR REPLACE INTO http_cache VALUES (?,?,?)", (cache_key, json.dumps(items), now()))
    is_upload = s["channel"] == UPLOADS
    cands = {}      # video_id -> max allowed length difference in seconds
    for it in items:
        ch, t = unescape(it["snippet"]["channelTitle"]), unescape(it["snippet"]["title"])
        if not same_artist(s["artist"], clean_channel(ch)):
            continue
        if ch.endswith(" - Topic") and exact_title(s["title"], t):
            # Uploads cannot play at all, so a different edit of the same song beats leaving it out.
            cands[it["id"]["videoId"]] = 25 if is_upload else 5
        elif is_upload and not ch.endswith(" - Topic"):
            parts = DASH_RE.split(t, maxsplit=1)
            if len(parts) == 2 and same_artist(s["artist"], parts[0]) and exact_title(s["title"], parts[1]):
                cands.setdefault(it["id"]["videoId"], 15.5)     # .5 marks "not a Topic version"
    best = None
    if cands:
        vids = yt.videos().list(part="contentDetails,status", id=",".join(cands)).execute()
        # An upload or album track is the album audio, so its own length is the target;
        # a music video has an intro, so use Deezer's length.
        target = s["duration_s"] if (is_upload or s["is_topic"]) else s["deezer_duration_s"]
        for v in vids.get("items", []):
            if embed_problem(v) or v["id"] == s["play_video_id"]:
                continue
            d = iso_seconds(v["contentDetails"]["duration"])
            diff = abs(d - target) if target and d else 0
            if target and diff > cands[v["id"]]:
                continue
            rank = (cands[v["id"]] == 15.5, diff)    # Topic versions first, then closest length
            if best is None or rank < best[1]:
                best = (v["id"], rank, d)
    if best:
        con.execute("UPDATE songs SET play_video_id=?, play_duration_s=?, swap_status='swapped' WHERE video_id=?",
                    (best[0], best[2], s["video_id"]))
        # The new version was just checked as playable.
        con.execute("INSERT OR REPLACE INTO playable VALUES (?,1,NULL,?)", (best[0], now()))
    else:
        con.execute("UPDATE songs SET swap_status='none_found' WHERE video_id=?", (s["video_id"],))
    con.commit()
    return int(best is not None), searched


def check_playable(yt, con, recheck=False):
    """Mark songs the embedded player cannot play: private, not embeddable, or blocked in the US.
    One videos.list call (1 unit) per 50 songs; only new or changed play IDs unless recheck."""
    rows = con.execute(f"SELECT DISTINCT play_video_id FROM songs WHERE category_id=? AND excluded=0 AND {IS_SONG}",
                       (MUSIC_CATEGORY,)).fetchall()
    ids = [r[0] for r in rows]
    if not recheck:
        known = {r[0] for r in con.execute("SELECT video_id FROM playable")}
        ids = [v for v in ids if v not in known]
    bad = 0
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        resp = yt.videos().list(part="status,contentDetails", id=",".join(chunk)).execute()
        found = {it["id"]: it for it in resp.get("items", [])}
        for vid in chunk:
            reason = embed_problem(found.get(vid))
            bad += reason is not None
            con.execute("INSERT OR REPLACE INTO playable VALUES (?,?,?,?)", (vid, int(reason is None), reason, now()))
        con.commit()
    # Blocked or removed album tracks join the swap queue so a playable version can be found.
    # Not private uploads: those are already queued. A finished "none_found" is not retried.
    con.execute("""UPDATE songs SET swap_status = NULL WHERE swap_status = 'swapped' AND play_video_id IN
                   (SELECT video_id FROM playable WHERE ok = 0)""")
    con.commit()
    print(f"Playable check: {len(ids)} videos checked ({(len(ids) + 49) // 50} units), {bad} cannot play embedded.")


def embed_problem(item):
    """None if the embedded player can play this video in the US, else the reason."""
    if not item:
        return "deleted"
    st, rr = item["status"], item.get("contentDetails", {}).get("regionRestriction", {})
    if st.get("privacyStatus") not in ("public", "unlisted"):
        return st.get("privacyStatus")
    if not st.get("embeddable", True):
        return "embedding not allowed"
    if "US" in rr.get("blocked", []) or ("allowed" in rr and "US" not in rr["allowed"]):
        return "blocked in the US"
    return None


def cmd_playable(args):
    check_playable(youtube(), db(), recheck=args.recheck)


# ---------------------------------------------------------------- choose, report, export

def chosen_tempos(con):
    """Return {video_id: (bpm, source, confidence)} using manual, then Deezer, then ReccoBeats."""
    by_vid = {}
    for r in con.execute("SELECT * FROM tempos"):
        by_vid.setdefault(r["video_id"], {})[r["source"]] = r
    out = {}
    for vid, src in by_vid.items():
        if "manual" in src:
            out[vid] = (src["manual"]["bpm"], "manual", "manual")
            continue
        dz, rb = src.get("deezer"), src.get("reccobeats")
        pick = dz or rb
        conf = pick["confidence"] or "low"
        if dz and rb:
            if tempo_agrees(dz["bpm"], rb["bpm"]):
                conf = "high" if conf != "low" else "low"
            else:
                # Gregory's call (Nov 29, 2026): when the two disagree, ReccoBeats wins.
                pick, conf = rb, "disagree"
        out[vid] = (pick["bpm"], pick["source"], conf)
    return out


def cmd_report(args):
    con = db()
    liked = con.execute("SELECT COUNT(*) FROM songs WHERE origin='liked'").fetchone()[0]
    excluded = con.execute("SELECT COUNT(*) FROM songs WHERE excluded=1").fetchone()[0]
    videos = con.execute(f"SELECT COUNT(*) FROM songs WHERE category_id=? AND excluded=0 AND NOT {IS_SONG}",
                         (MUSIC_CATEGORY,)).fetchone()[0]
    music = con.execute(f"SELECT * FROM songs WHERE category_id=? AND excluded=0 AND {IS_SONG}",
                        (MUSIC_CATEGORY,)).fetchall()
    tempos = chosen_tempos(con)
    have = [s for s in music if s["video_id"] in tempos]
    by_source, by_conf = {}, {}
    for s in have:
        bpm, src, conf = tempos[s["video_id"]]
        by_source[src] = by_source.get(src, 0) + 1
        by_conf[conf] = by_conf.get(conf, 0) + 1
    ups = [s for s in music if s["channel"] == UPLOADS]
    up_swapped = sum(1 for s in ups if s["swap_status"] == "swapped")
    up_no_artist = sum(1 for s in ups if not s["artist"])
    mv_rows = [s for s in music if not s["is_topic"] and s["channel"] != UPLOADS]
    mv = len(mv_rows)
    swapped = sum(1 for s in mv_rows if s["swap_status"] == "swapped")
    none_found = sum(1 for s in mv_rows if s["swap_status"] == "none_found")
    pairs = con.execute("SELECT COUNT(*) FROM pairs").fetchone()[0]
    print("Coverage report")
    print(f"  Liked videos:            {liked}")
    print(f"  Songs:                   {len(music)}  ({videos} music videos that are not songs, "
          f"{excluded} excluded by you)")
    pct = 100 * len(have) / len(music) if music else 0
    print(f"  With a tempo:            {len(have)}  ({pct:.1f}%)")
    for k, v in sorted(by_source.items()):
        print(f"      from {k:<11} {v}")
    for k, v in sorted(by_conf.items()):
        print(f"      confidence {k:<7} {v}")
    print(f"  Still need a tempo:      {len(music) - len(have)}  (see {NEEDS_CSV.name})")
    print(f"  Music video uploads:     {mv}  (swapped {swapped}, no album version {none_found}, "
          f"not checked {mv - swapped - none_found})")
    print(f"  Your private uploads:    {len(ups)}  (swapped {up_swapped}, artist unknown {up_no_artist}; "
          f"unswapped uploads are left out of library.json)")
    print(f"  Back to Back pairs:      {pairs}")

    pool = [s for s in have if tempos[s["video_id"]][1] != "manual"]
    random.seed(args.seed)
    sample = random.sample(pool, min(20, len(pool)))
    with SPOT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["artist", "title", "bpm", "source", "confidence", "link", "correct (y/n)"])
        for s in sample:
            bpm, src, conf = tempos[s["video_id"]]
            w.writerow([s["artist"], s["title"], bpm, src, conf,
                        f"https://music.youtube.com/watch?v={s['play_video_id']}", ""])
    print(f"Wrote {len(sample)} spot checks to {SPOT_CSV}")


def cmd_export(args):
    con = db()
    tempos = chosen_tempos(con)
    feel = {r["video_id"]: r for r in con.execute("SELECT * FROM features")}
    ends = {r["video_id"]: r["bpm_end"] for r in con.execute("SELECT * FROM tempo_ends")}
    songs, seen_ids, seen_names, dupes, unplayable = [], set(), set(), 0, 0
    blocked = {r[0] for r in con.execute("SELECT video_id FROM playable WHERE ok = 0")}
    for s in con.execute(f"SELECT * FROM songs WHERE category_id=? AND excluded=0 AND {IS_SONG} "
                         "ORDER BY liked_order", (MUSIC_CATEGORY,)):
        t = tempos.get(s["video_id"])
        if not t:
            continue      # rule 8: no tempo, never plays
        if s["channel"] == UPLOADS and s["swap_status"] != "swapped":
            continue      # private upload: cannot play in an embedded player
        if s["play_video_id"] in blocked:
            unplayable += 1
            continue      # not embeddable, private, or blocked in the US
        # The same song liked more than once (different uploads, or an upload swapped to a liked album track).
        name = (norm(s["artist"]), norm(FEAT_RE.sub("", clean_title(s["title"]))))
        if s["play_video_id"] in seen_ids or name in seen_names:
            dupes += 1
            continue
        seen_ids.add(s["play_video_id"])
        seen_names.add(name)
        song = {
            "id": s["play_video_id"], "likedId": s["video_id"], "liked": s["origin"] == "liked",
            "artist": s["artist"], "title": s["title"], "duration": s["play_duration_s"],
            "bpm": t[0], "bpmSource": t[1], "confidence": t[2],
        }
        f = feel.get(s["video_id"])
        if f and f["energy"] is not None and f["acousticness"] is not None:
            song.update(energy=f["energy"], acoustic=f["acousticness"],
                        dance=f["danceability"], valence=f["valence"])
        if t[1] == "manual" and s["video_id"] in ends:
            song["bpmEnd"] = ends[s["video_id"]]
        songs.append(song)
    # Pairs may point at a duplicate that was merged away, so map every video to its kept song.
    kept = {(norm(s["artist"]), norm(FEAT_RE.sub("", clean_title(s["title"])))): s["id"] for s in songs}
    play_id = {}
    for r in con.execute("SELECT video_id, artist, title FROM songs"):
        key = (norm(r["artist"]), norm(FEAT_RE.sub("", clean_title(r["title"]))))
        if key in kept:
            play_id[r["video_id"]] = kept[key]
    pairs = [[play_id[r["first_video_id"]], play_id[r["second_video_id"]]]
             for r in con.execute("SELECT * FROM pairs ORDER BY position")
             if r["first_video_id"] in play_id and r["second_video_id"] in play_id]
    LIBRARY_JSON.write_text(json.dumps({"version": 1, "generated": now(), "songs": songs, "pairs": pairs},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
    with_feel = sum(1 for s in songs if "energy" in s)
    print(f"Wrote {len(songs)} songs and {len(pairs)} pairs to {LIBRARY_JSON} ({dupes} duplicates merged, "
          f"{unplayable} cannot play embedded, {with_feel} with feel)")


def cmd_all(args):
    cmd_fetch(args)
    try:
        cmd_pairs(args)
    except SystemExit as e:
        print(e)
    cmd_tempo(args)
    cmd_report(args)
    cmd_export(args)


def main():
    p = argparse.ArgumentParser(description="YTM Tempo Mixer library builder")
    p.add_argument("--no-login", action="store_true", help="exit instead of opening a browser to sign in")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    for name in ("pairs", "all"):
        sp = sub.add_parser(name)
        sp.add_argument("--playlist", default="Back to Back")
    for name in ("tempo", "all"):
        sp = sub.choices[name] if name in sub.choices else sub.add_parser(name)
        sp.add_argument("--recheck", action="store_true", help="look up songs already checked")
    sp = sub.add_parser("playable")
    sp.add_argument("--recheck", action="store_true", help="check every song again, not just new ones")
    sp = sub.add_parser("swap")
    sp.add_argument("--max", type=int, default=70, help="max search.list calls (100 units each); leaves about 3,000 units a day for playlist exports")
    for name in ("report", "all"):
        sp = sub.choices[name] if name in sub.choices else sub.add_parser(name)
        sp.add_argument("--seed", type=int, default=None)
    sub.add_parser("export")
    sub.add_parser("features")
    args = p.parse_args()
    global NO_LOGIN
    NO_LOGIN = args.no_login
    {"fetch": cmd_fetch, "pairs": cmd_pairs, "tempo": cmd_tempo, "swap": cmd_swap, "features": cmd_features,
     "report": cmd_report, "export": cmd_export, "all": cmd_all, "playable": cmd_playable}[args.cmd](args)


if __name__ == "__main__":
    main()
