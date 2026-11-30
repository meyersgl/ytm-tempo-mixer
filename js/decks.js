// Two YouTube IFrame players. Uses only the documented IFrame Player API.
// Both players stay visible (at least 200 x 200 px) and audio is never separated from video.

export function loadYouTubeApi() {
  return new Promise(resolve => {
    if (window.YT && window.YT.Player) return resolve();
    window.onYouTubeIframeAPIReady = () => resolve();
    const s = document.createElement("script");
    s.src = "https://www.youtube.com/iframe_api";
    document.head.appendChild(s);
  });
}

export const STATE = { UNSTARTED: -1, ENDED: 0, PLAYING: 1, PAUSED: 2, BUFFERING: 3, CUED: 5 };

export class Deck {
  constructor(name, elementId, handlers) {
    this.name = name;
    this.handlers = handlers;
    this.song = null;
    this.state = STATE.UNSTARTED;
    this.stateSince = performance.now();
    this.preloading = false;   // loading muted; pause as soon as it starts so it is buffered
    this.preloaded = false;    // buffered and paused at startAt
    this.startAt = 0;
    this.ready = new Promise(resolve => {
      this.player = new YT.Player(elementId, {
        width: "100%",
        height: "100%",
        playerVars: { playsinline: 1, rel: 0, origin: location.origin },
        events: {
          onReady: () => resolve(),
          onStateChange: e => this._onState(e.data),
          onError: e => handlers.onError(this, e.data),
        },
      });
    });
  }

  _onState(s) {
    this.state = s;
    this.stateSince = performance.now();
    let buffering = false;     // true when this PLAYING only means the preload finished buffering
    if (s === STATE.PLAYING && this.preloading) {
      this.preloading = false;
      this.player.pauseVideo();
      this.player.seekTo(this.startAt, true);
      this.preloaded = true;
      buffering = true;
    }
    this.handlers.onState(this, s, buffering);
  }

  /** Load the next song muted so it buffers, then hold it paused. */
  preload(song, startAt = 0) {
    this.song = song;
    this.startAt = startAt;
    this.preloaded = false;
    this.preloading = true;
    this.player.mute();
    this.player.setVolume(0);
    this.player.loadVideoById({ videoId: song.id, startSeconds: startAt });
  }

  /** Start playing a song, using the preloaded copy when there is one. */
  play(song, startAt = 0, volume = 100) {
    this.stateSince = performance.now();   // the stall timer starts now, not when the deck was last used
    if (this.song && this.song.id === song.id && (this.preloaded || this.preloading)) {
      this.preloading = false;
      this.preloaded = false;
      this.player.playVideo();
    } else {
      this.song = song;
      this.preloading = false;
      this.preloaded = false;
      this.player.loadVideoById({ videoId: song.id, startSeconds: startAt });
    }
    this.player.unMute();
    this.setVolume(volume);
  }

  stop() {
    this.player.stopVideo();
    this.song = null;
    this.preloading = false;
    this.preloaded = false;
  }

  pause() { this.player.pauseVideo(); }
  resume() { this.player.playVideo(); }
  setVolume(v) { this.player.setVolume(Math.max(0, Math.min(100, Math.round(v)))); }
  time() { return (this.player.getCurrentTime && this.player.getCurrentTime()) || 0; }
  duration() { return (this.player.getDuration && this.player.getDuration()) || 0; }
}
