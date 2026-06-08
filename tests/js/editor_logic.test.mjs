/**
 * Headless logic test for the editor's store + player modules.
 *
 * Runs the REAL app/static/js/store.js and player.js against a live backend
 * (booted by the caller; BASE_URL points at it). The DOM-free logic — dirty
 * tracking, the changed-vs-ORIGINAL rule, save/finish/export flow, and the
 * player's chunk-boundary math — is asserted here; rendering is checked by
 * `node --check` + manual review since there is no browser by design.
 *
 * Usage:  BASE_URL=http://127.0.0.1:PORT node tests/js/editor_logic.test.mjs
 */
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const BASE = process.env.BASE_URL;
if (!BASE) {
  console.error("BASE_URL not set");
  process.exit(2);
}

// --- make api.js's relative fetch() work under Node ---
const realFetch = globalThis.fetch;
globalThis.fetch = (url, opts) =>
  realFetch(typeof url === "string" && url.startsWith("/") ? BASE + url : url, opts);

// --- minimal <audio> stub so player.js can run headless ---
class FakeAudio {
  constructor() {
    this._t = 0;
    this.duration = 60; // seconds (matches FakeBackend default 60s)
    this.paused = true;
    this.ended = false;
    this.playbackRate = 1;
    this.preload = "";
    this.src = "";
    this._listeners = {};
  }
  get currentTime() {
    return this._t;
  }
  set currentTime(v) {
    this._t = v;
  }
  addEventListener(type, fn) {
    (this._listeners[type] ||= []).push(fn);
  }
  removeEventListener(type, fn) {
    this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
  }
  play() {
    this.paused = false;
    (this._listeners.play || []).forEach((f) => f());
    return Promise.resolve();
  }
  pause() {
    this.paused = true;
    (this._listeners.pause || []).forEach((f) => f());
  }
  removeAttribute() {}
  load() {}
}
globalThis.Audio = FakeAudio;

const jsDir = path.resolve("app/static/js");
const { store } = await import(pathToFileURL(path.join(jsDir, "store.js")));
const { api } = await import(pathToFileURL(path.join(jsDir, "api.js")));
const { ChunkPlayer } = await import(pathToFileURL(path.join(jsDir, "player.js")));

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

// ---------- a helper that mirrors gen_fixtures' hand-built SRT ----------
function ts(ms) {
  const h = Math.floor(ms / 3600000);
  const m = Math.floor((ms % 3600000) / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  const x = ms % 1000;
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${p(h)}:${p(m)}:${p(s)},${p(x, 3)}`;
}
function srt(cues) {
  return cues
    .map((c, i) => `${i + 1}\n${ts(c[0])} --> ${ts(c[1])}\n${c[2]}\n`)
    .join("\n");
}

async function createJob(cues, windowSeconds = 5) {
  const fd = new FormData();
  fd.append("srt", new Blob([srt(cues)], { type: "application/x-subrip" }), "logic.srt");
  fd.append("media", new Blob(["logic-test-media-bytes"]), "clip.bin"); // FakeBackend -> 60s
  fd.append("name", "Logic Test");
  fd.append("window_seconds", String(windowSeconds));
  const res = await api.createJob(fd);
  return res.id;
}

// ---------------------------------------------------------------- store

test("store seeds a clean draft and reports not-dirty", async () => {
  store.clear();
  const id = await createJob([
    [0, 2000, "alpha"],
    [3000, 4000, "bravo"],
    [40000, 42000, "charlie"],
  ]);
  const job = await store.loadJob(id);
  assert.equal(job.status, "ready");
  assert.ok(job.chunk_count >= 2, "cues should spread across multiple chunks");

  const chunk = await api.getChunk(id, 0);
  store.setChunk(chunk);
  assert.equal(store.isDirty(), false);
  assert.deepEqual(
    store.edits().map((e) => e.text),
    chunk.cues.map((c) => c.current_text),
  );
});

test("store caches the job (no refetch for same id)", async () => {
  store.clear();
  const id = await createJob([[0, 2000, "x"]]);
  const a = await store.loadJob(id);
  const b = await store.loadJob(id);
  assert.equal(a, b, "same cached object");
});

test("editing makes the chunk dirty; reset discards it", async () => {
  store.clear();
  const id = await createJob([[0, 2000, "hello"]]);
  await store.loadJob(id);
  const chunk = await api.getChunk(id, 0);
  store.setChunk(chunk);
  const cue = chunk.cues[0];
  store.updateDraft(cue.cue_index, "HELLO EDITED");
  assert.equal(store.isDirty(), true);
  assert.equal(store.isCueDirty(cue), true);
  store.resetDraft();
  assert.equal(store.isDirty(), false);
  assert.equal(store.cueDraft(cue.cue_index), "hello");
});

test("save marks changed; the change is derived vs ORIGINAL", async () => {
  store.clear();
  const id = await createJob([[0, 2000, "original text"]]);
  await store.loadJob(id);
  let chunk = await api.getChunk(id, 0);
  store.setChunk(chunk);
  const cue = chunk.cues[0];

  store.updateDraft(cue.cue_index, "edited text");
  const fresh = await api.saveChunk(id, 0, store.edits());
  store.setChunk(fresh);
  store.syncJobChunk(fresh);
  assert.equal(fresh.changed, true);
  assert.equal(store.isDirty(), false);
  assert.equal(store.job.chunks[0].changed, true);
});

test("editing back to the ORIGINAL then saving clears changed", async () => {
  store.clear();
  const id = await createJob([[0, 2000, "baseline"]]);
  await store.loadJob(id);
  const chunk = await api.getChunk(id, 0);
  store.setChunk(chunk);
  const cue = chunk.cues[0];

  store.updateDraft(cue.cue_index, "temporarily different");
  store.setChunk(await api.saveChunk(id, 0, store.edits()));
  assert.equal(store.chunk.changed, true);

  store.updateDraft(cue.cue_index, "baseline"); // back to original
  const restored = await api.saveChunk(id, 0, store.edits());
  store.setChunk(restored);
  assert.equal(restored.changed, false, "identical to original => not changed");
});

test("finish-all flips allFinished and unlocks export", async () => {
  store.clear();
  const id = await createJob([
    [0, 2000, "a"],
    [3000, 4000, "b"],
    [40000, 42000, "c"],
  ]);
  await store.loadJob(id);
  assert.equal(store.allFinished(), false);

  // export blocked until everything is finished
  await assert.rejects(() => api.exportJob(id), (e) => e.status === 409);

  for (const chunk of store.job.chunks) {
    const out = await api.setFinished(id, chunk.idx, true);
    store.setChunkFinished(chunk.idx, out.finished);
  }
  assert.equal(store.allFinished(), true);

  const created = await api.exportJob(id);
  assert.ok(created.filename.endsWith(".srt"));
  await store.refreshExports();
  assert.equal(store.job.exports.length, 1);
});

// ---------------------------------------------------------------- player

test("player stop point equals the chunk end within the media", () => {
  const p = new ChunkPlayer("job", 60000);
  p.setChunk(0, 2000);
  assert.equal(p.stopMs, 2000);
  assert.equal(p.hasAudio, true);
  assert.equal(p.startMs, 0);
});

test("player clamps the stop point to the audio duration", () => {
  const p = new ChunkPlayer("job", 60000);
  p.setChunk(50000, 70000); // chunk extends past the 60s media
  assert.equal(p.stopMs, 60000, "stop clamps to audio EOF");
  assert.equal(p.hasAudio, true);
});

test("player reports no audio for a chunk beyond the media", () => {
  const p = new ChunkPlayer("job", 60000);
  p.setChunk(60000, 65000); // entirely past EOF
  assert.equal(p.hasAudio, false);
});

test("player seek clamps to the chunk range", () => {
  const p = new ChunkPlayer("job", 60000);
  p.setChunk(10000, 20000);
  p.seekToMs(5000); // below start
  assert.equal(p.currentMs, 10000);
  p.seekToMs(999999); // above stop
  assert.equal(p.currentMs, 20000);
  p.seekToMs(15000);
  assert.equal(p.currentMs, 15000);
});

// ---------------------------------------------------------------- run

let failed = 0;
for (const [name, fn] of tests) {
  try {
    await fn();
    console.log(`ok   - ${name}`);
  } catch (err) {
    failed++;
    console.error(`FAIL - ${name}\n       ${err.message}`);
  }
}
console.log(`\n${tests.length - failed}/${tests.length} passed`);
process.exit(failed ? 1 : 0);
