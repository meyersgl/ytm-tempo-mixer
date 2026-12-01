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
   - Pulls liked songs from the Liked videos playlist (`playlistItems.list?playlistId=LL`, then `videos.list`
     by id, about 142 units). `videos.list?myRating=like` stops near 1,000 results, so it is not used.
   - Only category 10 (Music) videos are considered, and of those only real songs: Topic channel audio,
     Gregory's uploads, or anything Deezer recognized. Lessons, interviews, podcasts and live videos are
     tagged Music by their channels, so they are dropped this way.
   - The same song liked from several releases is merged (same artist and title) in `library.json`.
   - Splits artist and title. "Artist - Topic" channels are official album audio.
   - "Music Library Uploads" are Gregory's private uploads: no artist in the API and they cannot play in an
     embedded player. Artist is guessed on Deezer (title plus exact length, library artists first, cover acts
     rejected); risky guesses go to `builder/data/uploads_check.csv` for Gregory to correct. Unswapped uploads
     are left out of `library.json`.
   - Swaps music video uploads and private uploads (uploads first) for the album version via `search.list`
     with `"Provided to YouTube"` in the query (100 units each, 90 per day by default; every result cached).
   - Tempo lookup: Deezer search (artist, title, length) gives the ISRC and Deezer BPM (often 0); ReccoBeats
     `/v1/audio-features?ids=<ISRC>` (up to 40 per call) gives `tempo`. Manual beats both. Deezer first when
     they agree; ReccoBeats wins when they disagree (Gregory's call, Nov 29, 2026).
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
5b. Same feel (Gregory, Nov 29, 2026): energy and acousticness within 0.15 of the current song, then 0.25,
   tried inside each tempo window before it widens; if nothing fits, the 5 closest in feel. Songs with no feel
   data count as 0.2 away. Feel comes from ReccoBeats audio features (`features` table, cached, no quota).
6. No repeat songs in a session; an artist not again within 10 songs.
7. A song skipped in its first 30 seconds drops out for the session.
3b. Start and end tempo (Gregory, Nov 30, 2026): a song that speeds up or slows down can have `bpmEnd` in
   `library.json` (manual only: type `72-102` in the bpm column of `needs_tempo.csv` or `tempo_review.csv`, or fill
   a `bpm_end` column; stored in `tempo_ends`). The next pick aims at the current song's end tempo and a
   candidate is matched on its start tempo. Quick cut when the jump from end to start is over 8%.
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

- [x] App stays in Testing mode (Gregory, Nov 29, 2026): builder token expires after 7 days and the builder
      reopens the browser sign in when it does.
- [ ] Phase 2 in progress (started Nov 29, 2026). Builder: `builder/build.py` (venv in `builder/.venv`).
      Now: 3,516 likes, 3,152 songs, 100% with a tempo (82 manual), 2,346 unique songs exported
      (579 duplicates merged), 5 Back to Back pairs. Upload artists checked by Gregory (Nov 29, 2026).
      Excel turns video IDs that start with "-" into #NAME?; the importers fall back to artist and title.
      Swap: 51 of 385 done on day 1; run `swap` once per day until "Still to do: 0".
      Spot checks: 20 of 20 right (Nov 29, 2026; seed 1; 2 double time, Heroin Girl 151.4 vs about 150).
      `needs_tempo.csv` complete (Nov 29, 2026); 5 songs excluded by Gregory.
      Phase 2 done criteria left: swaps (uploads and music videos), about 3 more daily runs.
      Playable check (Nov 29, 2026): 406 album tracks are blocked in the US and 223 uploads are private;
      they leave library.json and join the swap queue (322 songs, about 4 daily runs) unless another
      release of the same song already plays.
      Routine "YTM Tempo Mixer daily swap" (trig_01Q2vQDcrCwYgxUzP27m31ci) runs `--no-login swap` then
      `export` daily at 7:00 AM Chicago on the PC (bridge environment). Turn it off when a run reports
      "Swapped 0 ... Searches used: 0": https://claude.ai/code/routines
- [x] Phase 3 done (Nov 29, 2026): live site, 80 minutes, 20 songs, 19 blends, every song played to its
      length minus the 10 s blend (no dead air, no skips, no errors), no ads. Noticed for Phase 4: tempo drifted
      from 103 to about 88 (target tempo will fix), Soundgarden twice within 4 songs (artist gap of 10).
      Live DJ built (`index.html`, `style.css`, `js/`). Picker already applies
      half/double time, no repeats, no artist twice in a row, early skip drops out. `?fast=1` test mode starts
      each song 45 s before its end. Test mode run on localhost: 16 songs, 15 transitions, no dead air,
      one embedding error recovered. Waiting on Gregory: one hour on the PC, live site.
      Ads (Nov 29, 2026): embeds played ads until Chrome allowed third-party cookies for meyersgl.github.io
      (address bar eye icon, or chrome://settings/cookies). Premium in embeds needs a youtube.com sign in
      plus that setting; the phone will need the same.
      Google account box sits top right beside Library (Gregory's request).
- [ ] Phase 4 built (Nov 29, 2026): picker has Back to Back pairs, artist gap of 10 (shrinks to 5, then 1, only
      when nothing fits 12%), target tempo (each pick moves 3% toward it, then holds), Up next with 3 picks and
      Reshuffle, styles classic blend, fade under, quick cut (pairs and jumps over 8% always cut), settings saved
      in localStorage, phone layout (decks 355 x 200 at 390 px wide). Fixed: first song was skipped as stalled.
      Feel match added (Interpol, Harry Belafonte and the Pixies kept landing together): 2,061 of 2,153
      exported songs have feel; `build.py features` fills it, `tempo` updates it, `export` writes energy,
      acoustic, dance, valence. `?fast` exposes `window.mixer` for tests.
      Two hour test (Nov 29, 2026, live site, before the feel match): 37 songs over 137 minutes, target 120 held
      113.9 to 124.5, check_log.py found every rule followed, no dead air, no skips or errors. No pair came up
      (4 pairs in 2,153 songs); pairs were checked on localhost. Gregory heard a Back to Back pair on the live
      site (Nov 30, 2026: Journey, Lovin' Touchin' Squeezin' into City of the Angels) with a perfect transition.
- [x] Phase 4 done (Nov 30, 2026): feel session on the live site, 79 songs over 312 minutes, every pick within 4%
      tempo and the strict 0.15 feel limit, every rule followed, no dead air; one song not embeddable was
      replaced while preloading.
- [x] Phase 5 done (Nov 30, 2026): Export card on the page (`js/export.js`). Plans a set of 1 to 3 hours with
      `pickNext` (target tempo from Mix settings; opens near the target; finishes a Back to Back pair), saves a
      private playlist "Tempo Set YYYY-MM-DD NNN BPM" with description starting "Made by YTM Tempo Mixer."
      (only playlists with that marker are ever deleted, after a full save, when the box is ticked).
      Retries 409 and 5xx; on quota or expired sign in it keeps its place and the button becomes Continue saving.
      Cost: 50 + 50 per song (2 hours is about 1,600 units). Tested on localhost with a fake API first.
      Swap default lowered from 90 to 70 searches a day so about 3,000 units stay free for exports while the
      routine runs (quota resets 2 AM Chicago). Gregory saved a set on the live site and it played in YouTube Music on the phone with the screen off.
      Pause fix (Nov 30, 2026): playing a deck by hand after Pause both resumes the mixer; pauses are logged
      ("Paused.", "Resumed after N s.") and check_log.py subtracts paused time.
      GitHub Pages caches files 10 minutes: bump every `?v=` in `index.html` and the imports in `js/app.js` on each web app change,
      and after pushing, wait for that commit's Pages run (`gh run list --commit <sha>`) before checking.
- [x] Strawberry Fields version error closed (Nov 30, 2026): "Tempo Set 2026-11-30 156 BPM" had the Stereo Mix 2015
      release (Deezer said 197.8 BPM, ReccoBeats 96.7). Three releases were liked and never merged (titles differ).
      Take 4 and Stereo Mix 2015 are excluded in `library.db`; only Remastered 2009 (100.1 BPM) is exported. Gregory's
      new set had no wrong version. Data fix only, no code change. Led to `tempo_review.csv` and start and end tempos.
