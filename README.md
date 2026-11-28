# YTM Tempo Mixer

Plays my liked YouTube Music songs nonstop, picking each next song at a tempo close to the one
playing now.

**Live site:** https://meyersgl.github.io/ytm-tempo-mixer/ (in progress)

## Two modes

- **Live DJ:** two YouTube players in the browser, the next song blends in before the current one
  ends, so there is never dead air. The page stays open and the screen stays on, as YouTube's rules
  require.
- **Playlist export:** builds a tempo matched set and saves it as a YouTube Music playlist, for
  background play in the YouTube Music app.

## How it works

A Python script on my PC reads my liked songs, looks up each song's tempo (Deezer first, then
ReccoBeats, then my own entry), and writes a library file. The web page loads that file and picks
songs within a few percent of the current tempo.

My library data never goes in this repository.

## Credits

Inspired by [DJ Platine](https://github.com/bjames1-web/dj-platine).

Uses YouTube API Services. By using it you agree to the
[YouTube Terms of Service](https://www.youtube.com/t/terms). Not affiliated with or endorsed by
YouTube, Google, Deezer or ReccoBeats.
