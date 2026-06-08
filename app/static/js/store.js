/** Editor state: cached JobDetail, current chunk, and the per-chunk edit draft.
 *
 * Unsaved edits live ONLY here in `draft` (a Map cue_index -> text). There is
 * no server endpoint for drafts, so switching chunks without saving simply
 * discards the draft — exactly the required behaviour. "Changed" is always the
 * SAVED text vs the immutable ORIGINAL (never the draft, never the last commit).
 */

import { api } from "./api.js";

export const store = {
  job: null, // cached JobDetail
  chunk: null, // current ChunkDetail
  draft: new Map(), // cue_index -> working text for the current chunk

  async loadJob(id, { force = false } = {}) {
    if (!force && this.job && this.job.id === id) return this.job;
    this.job = await api.getJob(id);
    return this.job;
  },

  setChunk(chunkDetail) {
    this.chunk = chunkDetail;
    this.draft = new Map(chunkDetail.cues.map((c) => [c.cue_index, c.current_text]));
  },

  updateDraft(cueIndex, text) {
    this.draft.set(cueIndex, text);
  },

  resetDraft() {
    if (this.chunk) {
      this.draft = new Map(this.chunk.cues.map((c) => [c.cue_index, c.current_text]));
    }
  },

  cueDraft(cueIndex) {
    return this.draft.has(cueIndex) ? this.draft.get(cueIndex) : "";
  },

  isCueDirty(cue) {
    return this.draft.get(cue.cue_index) !== cue.current_text;
  },

  isDirty() {
    if (!this.chunk) return false;
    return this.chunk.cues.some((c) => this.draft.get(c.cue_index) !== c.current_text);
  },

  /** Edits to submit on Save: every cue in the chunk with its current draft text. */
  edits() {
    return this.chunk.cues.map((c) => ({
      cue_index: c.cue_index,
      text: this.draft.has(c.cue_index) ? this.draft.get(c.cue_index) : c.current_text,
    }));
  },

  /** Keep the cached job's chunk summary in sync with a fresh ChunkDetail. */
  syncJobChunk(chunkDetail) {
    const summary = this.job && this.job.chunks.find((c) => c.idx === chunkDetail.idx);
    if (summary) {
      summary.finished = chunkDetail.finished;
      summary.changed = chunkDetail.changed;
    }
    this._recount();
  },

  setChunkFinished(idx, finished) {
    const summary = this.job && this.job.chunks.find((c) => c.idx === idx);
    if (summary) summary.finished = finished;
    this._recount();
  },

  _recount() {
    if (!this.job) return;
    this.job.finished_count = this.job.chunks.filter((c) => c.finished).length;
    this.job.changed_count = this.job.chunks.filter((c) => c.changed).length;
  },

  allFinished() {
    return Boolean(
      this.job && this.job.chunk_count > 0 && this.job.finished_count === this.job.chunk_count,
    );
  },

  async refreshExports() {
    if (this.job) this.job.exports = await api.listExports(this.job.id);
  },

  clear() {
    this.job = null;
    this.chunk = null;
    this.draft = new Map();
  },
};
