/**
 * Executes the REAL editor render code (app/static/js/editor.js) against a
 * live backend using a minimal DOM shim — catches runtime render bugs that
 * `node --check` (syntax only) cannot. Boot the server first; BASE_URL points
 * at it.
 *
 * Usage:  BASE_URL=http://127.0.0.1:PORT node tests/js/editor_render.test.mjs
 */
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

import "./dom_shim.mjs";

const BASE = process.env.BASE_URL;
if (!BASE) {
  console.error("BASE_URL not set");
  process.exit(2);
}

const realFetch = globalThis.fetch;
globalThis.fetch = (url, opts) =>
  realFetch(typeof url === "string" && url.startsWith("/") ? BASE + url : url, opts);

class FakeAudio {
  constructor() {
    this._t = 0;
    this.duration = 60;
    this.paused = true;
    this.ended = false;
    this.playbackRate = 1;
    this._l = {};
  }
  get currentTime() { return this._t; }
  set currentTime(v) { this._t = v; }
  addEventListener(t, f) { (this._l[t] ||= []).push(f); }
  removeEventListener(t, f) { this._l[t] = (this._l[t] || []).filter((x) => x !== f); }
  play() { this.paused = false; (this._l.play || []).forEach((f) => f()); return Promise.resolve(); }
  pause() { this.paused = true; (this._l.pause || []).forEach((f) => f()); }
  removeAttribute() {}
  load() {}
}
globalThis.Audio = FakeAudio;

const jsDir = path.resolve("app/static/js");
const { api } = await import(pathToFileURL(path.join(jsDir, "api.js")));
const { store } = await import(pathToFileURL(path.join(jsDir, "store.js")));
const { renderEditor } = await import(pathToFileURL(path.join(jsDir, "editor.js")));

function ts(ms) {
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${p(Math.floor(ms / 3600000))}:${p(Math.floor((ms % 3600000) / 60000))}:${p(
    Math.floor((ms % 60000) / 1000),
  )},${p(ms % 1000, 3)}`;
}
function srt(cues) {
  return cues.map((c, i) => `${i + 1}\n${ts(c[0])} --> ${ts(c[1])}\n${c[2]}\n`).join("\n");
}
async function createJob(cues, windowSeconds = 5) {
  const fd = new FormData();
  fd.append("srt", new Blob([srt(cues)], { type: "application/x-subrip" }), "render.srt");
  fd.append("media", new Blob(["render-test-media"]), "clip.bin");
  fd.append("name", "Render Test");
  fd.append("window_seconds", String(windowSeconds));
  return (await api.createJob(fd)).id;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("renders a populated chunk without throwing and shows its content", async () => {
  store.clear();
  const id = await createJob([
    [0, 2000, "first cue text"],
    [3000, 4000, "second cue text"],
    [40000, 42000, "later cue text"],
  ]);
  const root = new globalThis.Element("div");
  const dispose = await renderEditor(root, { id, idx: "0" });

  const text = root.textContent;
  assert.match(text, /Render Test/, "job name rendered");
  assert.match(text, /first cue text/, "cue text rendered");
  assert.match(text, /Save/, "save control rendered");
  assert.match(text, /History/, "history panel rendered");
  assert.match(text, /Finished/, "finish toggle rendered");

  // textareas exist for each cue in the chunk
  const textareas = root.findAll("textarea");
  assert.ok(textareas.length >= 1, "at least one cue textarea");

  // simulate editing: dirty UI should light up
  const ta = textareas[0];
  ta.value = "EDITED";
  ta.dispatch("input", { target: ta });
  assert.equal(store.isDirty(), true, "store is dirty after input");

  dispose();
});

test("renders an empty (cue-less) chunk with the silence placeholder", async () => {
  store.clear();
  // window 5s, media 60s, single early cue -> trailing chunks have no cues
  const id = await createJob([[0, 1000, "only cue"]]);
  const job = await store.loadJob(id);
  const lastIdx = job.chunk_count - 1;
  assert.ok(lastIdx >= 1, "expected multiple chunks incl. a trailing silent one");

  const root = new globalThis.Element("div");
  const dispose = await renderEditor(root, { id, idx: String(lastIdx) });
  assert.match(root.textContent, /No subtitles fall in this chunk/);
  assert.equal(root.findAll("textarea").length, 0, "no editable cues in a silent chunk");
  dispose();
});

test("surfaces job warnings (cues past media end) in the editor", async () => {
  store.clear();
  // single cue ending at 90s but FakeBackend media is 60s -> cue-past-media warning
  const id = await createJob([[0, 90000, "long cue past the media end"]], 30);
  const job = await store.loadJob(id);
  assert.ok((job.warnings || []).some((w) => /past the end of the media/.test(w)),
    "backend should record a cue-past-media warning");

  const root = new globalThis.Element("div");
  const dispose = await renderEditor(root, { id, idx: "0" });
  assert.match(root.textContent, /Heads up/, "warning banner rendered");
  assert.match(root.textContent, /past the end of the media/);
  dispose();
});

test("export control appears only after every chunk is finished", async () => {
  store.clear();
  const id = await createJob([
    [0, 1000, "a"],
    [3000, 4000, "b"],
    [40000, 41000, "c"],
  ]);
  const job = await store.loadJob(id);
  for (const chunk of job.chunks) await api.setFinished(id, chunk.idx, true);

  // Simulate a fresh editor entry (the resume route force-refreshes the cache).
  store.clear();
  const root = new globalThis.Element("div");
  const dispose = await renderEditor(root, { id, idx: "0" });
  assert.match(root.textContent, /Export final SRT/, "export button shown when all finished");
  dispose();
});

let failed = 0;
for (const [name, fn] of tests) {
  try {
    await fn();
    console.log(`ok   - ${name}`);
  } catch (err) {
    failed++;
    console.error(`FAIL - ${name}\n       ${err.stack || err.message}`);
  }
}
console.log(`\n${tests.length - failed}/${tests.length} passed`);
process.exit(failed ? 1 : 0);
