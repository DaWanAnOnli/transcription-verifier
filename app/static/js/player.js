/** Chunk-scoped audio playback over a single shared <audio> element.
 *
 * Playback is seek-based: one extracted audio track per job is reused for
 * every chunk. When a chunk is opened we seek to its start and stop exactly
 * at its end via two independent layers:
 *   1. a precise setTimeout armed on play (boundary accuracy), and
 *   2. a `timeupdate` clamp (a safety net if the timer drifts/misses).
 * The stop point is clamped to the real audio duration so chunks that extend
 * past the end of the media (subtitles beyond the audio) stop cleanly at EOF.
 */

import { audioUrl } from "./api.js";

// One <audio> element, reused across chunks of the same job so navigation
// doesn't re-download or re-buffer the track.
let sharedAudio = null;
let sharedJobId = null;

function audioFor(jobId) {
  if (sharedAudio && sharedJobId === jobId) return sharedAudio;
  if (sharedAudio) {
    sharedAudio.pause();
    sharedAudio.removeAttribute("src");
    sharedAudio.load();
  }
  sharedAudio = new Audio();
  sharedAudio.preload = "auto";
  sharedAudio.src = audioUrl(jobId);
  sharedJobId = jobId;
  return sharedAudio;
}

export class ChunkPlayer {
  constructor(jobId, fallbackDurationMs) {
    this.audio = audioFor(jobId);
    this.fallbackDurationMs = fallbackDurationMs || 0;
    this.startMs = 0;
    this.chunkEndMs = 0;
    this.stopMs = 0;
    this._timer = null;
    this._pendingSeekMs = null;
    this._uiCb = null;

    this._onTimeUpdate = () => this._handleTimeUpdate();
    this._onPlay = () => this._arm();
    this._onPause = () => {
      this._clearTimer();
      this._emit();
    };
    this._onLoaded = () => {
      this._recomputeStop();
      this._applyPendingSeek();
      this._emit();
    };
    this._onEnded = () => {
      this._clearTimer();
      this._emit();
    };
    this.audio.addEventListener("timeupdate", this._onTimeUpdate);
    this.audio.addEventListener("play", this._onPlay);
    this.audio.addEventListener("pause", this._onPause);
    this.audio.addEventListener("loadedmetadata", this._onLoaded);
    this.audio.addEventListener("ended", this._onEnded);
  }

  get audioDurationMs() {
    const d = this.audio.duration;
    return Number.isFinite(d) && d > 0 ? d * 1000 : this.fallbackDurationMs;
  }

  get currentMs() {
    return this.audio.currentTime * 1000;
  }

  get playing() {
    return !this.audio.paused && !this.audio.ended;
  }

  /** True when this chunk's time range contains any actual audio. */
  get hasAudio() {
    return this.stopMs > this.startMs && this.startMs < this.audioDurationMs;
  }

  setChunk(startMs, endMs) {
    this.pause();
    this.startMs = startMs;
    this.chunkEndMs = endMs;
    this._recomputeStop();
    this._pendingSeekMs = startMs;
    this._applyPendingSeek();
    this._emit();
  }

  _recomputeStop() {
    this.stopMs = Math.min(this.chunkEndMs, this.audioDurationMs);
  }

  _applyPendingSeek() {
    if (this._pendingSeekMs === null) return;
    const target = Math.min(this._pendingSeekMs, Math.max(this.audioDurationMs - 1, 0));
    try {
      this.audio.currentTime = target / 1000;
      this._pendingSeekMs = null;
    } catch {
      /* metadata not ready yet — retried on loadedmetadata */
    }
  }

  play() {
    if (!this.hasAudio) return;
    if (this.currentMs >= this.stopMs - 5 || this.currentMs < this.startMs) {
      this.audio.currentTime = this.startMs / 1000;
    }
    this.audio.play().catch(() => {
      /* autoplay/availability errors are non-fatal */
    });
  }

  pause() {
    this.audio.pause();
  }

  toggle() {
    if (this.playing) this.pause();
    else this.play();
  }

  replay() {
    this.audio.currentTime = this.startMs / 1000;
    this.play();
  }

  seekToMs(ms) {
    const clamped = Math.min(Math.max(ms, this.startMs), this.stopMs);
    this.audio.currentTime = clamped / 1000;
    if (this.playing) this._arm();
    this._emit();
  }

  _arm() {
    this._clearTimer();
    const rate = this.audio.playbackRate || 1;
    const remainingMs = (this.stopMs - this.currentMs) / rate;
    if (remainingMs <= 0) {
      this._stopAtBoundary();
      return;
    }
    this._timer = setTimeout(() => this._stopAtBoundary(), remainingMs);
    this._emit();
  }

  _clearTimer() {
    if (this._timer) {
      clearTimeout(this._timer);
      this._timer = null;
    }
  }

  _stopAtBoundary() {
    this._clearTimer();
    this.audio.pause();
    this.audio.currentTime = this.stopMs / 1000;
    this._emit();
  }

  _handleTimeUpdate() {
    if (this.currentMs >= this.stopMs) {
      this._stopAtBoundary();
      return;
    }
    this._emit();
  }

  onUi(cb) {
    this._uiCb = cb;
  }

  _emit() {
    if (this._uiCb) this._uiCb(this.currentMs, this.playing);
  }

  dispose() {
    this._clearTimer();
    this.audio.pause();
    this.audio.removeEventListener("timeupdate", this._onTimeUpdate);
    this.audio.removeEventListener("play", this._onPlay);
    this.audio.removeEventListener("pause", this._onPause);
    this.audio.removeEventListener("loadedmetadata", this._onLoaded);
    this.audio.removeEventListener("ended", this._onEnded);
    this._uiCb = null;
    // The shared element is left intact (paused) for reuse by the next chunk.
  }
}
