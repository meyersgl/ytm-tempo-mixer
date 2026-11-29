# YTM Tempo Mixer

A free web app, hosted on GitHub Pages, that plays Gregory's 3,000+ liked YouTube Music songs
nonstop, picking each next song at a tempo close to the one playing now.

- Live site: https://meyersgl.github.io/ytm-tempo-mixer/
- Full plan (Claude Doc): https://claude.ai/artifact/RvvfiVWSz34SkxwDaf7aVi
- Inspiration: https://github.com/bjames1-web/dj-platine (MIT, Android). Its `app/src/main/assets/decks.html`
  is the main reference for the two deck mixing logic. Do not copy the Kotlin code.

## Working with Gregory

- Call him Gregory, never Greg.
- Windows PC, PowerShell 5.1, Notepad++. Local clone lives at `C:\Users\grego\Documents\Claude\YTM-Tempo-Mixer`.
- Say which window every command goes in (Windows PowerShell, browser, Google Cloud console).
- When he is mid task: one step at a time, wait for "done" before the next step.
- Give complete files and ready to paste commands, no placeholders unless unavoidable.
- Verify results yourself with tools instead of asking him to check.
- Never print or commit secrets (tokens, client secrets, private keys).
- Flag archived or unmaintained packages before using them.
- Text meant for other people (README, UI copy) uses no hyphens or dashes as punctuation.

## Hard constraints (YouTube API policies)

- No background play: Live DJ mode needs the page open and the screen on (phone and PC, no minimizing).
- Never separate or hide audio from video. Both players stay visible, at least 200 x 200 px.
- Use only the documented YouTube Data API v3 and IFrame Player API. No unofficial APIs, no downloading.
- Data API quota is 10,000 units per day: `videos.list` = 1 per page of 50, `search.list` = 100,
  `playlistItems.insert` = 50, `playlists.insert` = 50, `playlists.delete` = 50.

## Architecture

No server. Two parts:

1. `builder/` (Python, runs on Gregory's PC)
   - OAuth Desktop client (`builder/client_secret.json`, gitignored).
   - Pulls liked songs with `videos.list?myRating=like` (about 60 pages).
   - Splits artist and title. "Artist - Topic" channels are official album audio.
   - Swaps music video uploads for the album version via `search.list` (100 units each, so batches
     run over several days; cache every result).
   - Tempo lookup order: Deezer search (match on length, measured BPM), then ReccoBeats, then manual.
   - Songs with no tempo go to `builder/data/needs_tempo.csv` (artist, title, link, empty BPM column).
     Gregory fills in BPM; the builder reads it back as source `manual`.
   - Stores everything in SQLite (`builder/data/library.db`): tables `songs`, `tempos` (source, bpm,
     confidence), `pairs` (Back to Back playlist pairs, in order).
   - Exports `builder/data/library.json` for the web app.
2. Web app (static files at repo root, served by GitHub Pages)
   - Google Identity Services token flow in the browser, OAuth Web client limited to
     `https://meyersgl.github.io` and `http://localhost:8000`. Client ID is public; no secret in the browser.
   - Loads `library.json` with a file picker, stores it in IndexedDB on each device.
   - Song picker feeds two YouTube IFrame decks (Live DJ) or the playlist exporter (Export mode).
   - Runs in Chrome on the Windows PC and on the Android phone.

`library.json`, `library.db` and anything in `builder/data/` never go in the repo (the repo is public).

## Song picking rules

1. Back to Back first: if the current song is the first of a pair in the Back to Back playlist, its partner plays next.
2. Tempo window: within 4% of current BPM; widen to 8%, then 12% if nothing fits.
3. Half and double time count as a match (70 can follow 140).
4. Optional target tempo: picks drift slowly toward it.
5. No artist twice in a row, except a Back to Back pair.
6. No repeat songs in a session; an artist not again within 10 songs.
7. A song skipped in its first 30 seconds drops out for the session.
8. Known tempo required: a song with no tempo never plays, Back to Back pairs included.

Each pick is random among songs that pass every rule.

## Transitions (Live DJ)

- Next song starts 10 seconds before the current one ends (adjustable 4 to 20). Full songs play.
- Idle deck loads and buffers the next song 30 seconds early, muted.
- Styles: classic blend, fade under, quick cut (big tempo jumps and Back to Back pairs).
- Controls: Skip, Mix now, Pause both, Up next (next 3 picks, reshuffle).

## Export mode

Plan a full set with the same rules, create a new playlist named like
"Tempo Set 2026-11-28 125 BPM", delete old sets whole (cheaper than removing items).
Plays in the YouTube Music app with background play (Gregory has Premium).

## Build phases

1. Setup: repo, Pages, Google Cloud project, YouTube Data API, OAuth clients.
   Done when: page loads on PC and phone, and Google sign in shows his channel name.
2. Tempo database (builder).
   Done when: coverage report, 20 spot checks right, needs_tempo.csv complete, music videos swapped.
3. Live DJ basic: two decks, tempo window, classic blend, skip, Mix now.
   Done when: one hour with no dead air on the PC, and Premium shows no ads.
4. Rules and polish: pairs, artist gap, half/double time, target tempo, other styles, phone layout.
   Done when: a two hour set follows every rule, checked against a play log.
5. Playlist export.
   Done when: an exported set plays in YouTube Music with the screen off.

## Status

- [x] Plan approved (Nov 28, 2026)
- [x] Repo created
- [x] GitHub Pages on (live Nov 28, 2026)
- [x] Google Cloud project "YTM Tempo Mixer" created
- [x] YouTube Data API enabled, OAuth consent (External, Testing, Gregory as test user; scopes youtube.readonly and youtube)
- [x] OAuth Web client "YTM Tempo Mixer Web" created; Client ID in `config.js` (origins: meyersgl.github.io, localhost:8000)
- [x] Local clone at C:\Users\grego\Documents\Claude\YTM-Tempo-Mixer
- [x] OAuth Desktop client "YTM Tempo Mixer Builder" created; JSON saved to `builder/client_secret.json` on the PC (gitignored)
- [x] Branding: home page and privacy policy (`privacy.html`) links set; Gregory's Gmail is now a test user
      (adding it failed as "ineligible" until Branding was complete)
- [x] Phase 1 done (Nov 29, 2026): sign in test on `index.html` shows the channel name on PC (localhost:8000) and phone (live site)

Next for Claude Code: start Phase 2 (builder). App is still in Testing mode, so Desktop refresh tokens expire after
7 days; decide with Gregory whether to publish the app (Audience page, Publish app) before the builder relies on them.
