/** Chunk editor: playback, per-cue editing with dirty/discard tracking,
 *  save/finish with timestamped history, navigation, export, and resume.
 */

import { api, exportDownloadUrl, workingSrtUrl } from "./api.js";
import { ChunkPlayer } from "./player.js";
import { navigate, setNavigationGuard } from "./router.js";
import { store } from "./store.js";
import { el, errorMessage, fmtDateTime, fmtTime, showToast } from "./ui.js";

let positionTimer = null;

function persistPosition(jobId, idx) {
  if (positionTimer) clearTimeout(positionTimer);
  positionTimer = setTimeout(() => {
    api.setPosition(jobId, idx).catch(() => {});
  }, 400);
}

export async function renderEditor(root, params) {
  const jobId = params.id;
  const idx = Number(params.idx);

  const job = await store.loadJob(jobId);
  if (job.status !== "ready") {
    showToast("This job is not ready for editing.", "error");
    navigate("/");
    return () => {};
  }
  if (!Number.isInteger(idx) || idx < 0 || idx >= job.chunk_count) {
    const clamped = Math.min(Math.max(Number.isFinite(idx) ? idx : 0, 0), job.chunk_count - 1);
    navigate(`/jobs/${jobId}/chunks/${clamped}`);
    return () => {};
  }

  const chunk = await api.getChunk(jobId, idx);
  store.setChunk(chunk);
  store.syncJobChunk(chunk);
  persistPosition(jobId, idx);

  const player = new ChunkPlayer(jobId, job.duration_ms);
  player.setChunk(chunk.start_ms, chunk.end_ms);

  // ----- navigation guard (discard-on-switch) + tab-close guard -----
  const guard = async () => {
    if (!store.isDirty()) return true;
    const ok = window.confirm("You have unsaved changes in this chunk. Discard them?");
    if (ok) store.resetDraft();
    return ok;
  };
  const beforeUnload = (event) => {
    if (store.isDirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  };
  setNavigationGuard(guard);
  window.addEventListener("beforeunload", beforeUnload);

  // ----- stable layout: top + player + bottom (player survives re-renders) -----
  const topEl = el("div");
  const playerEl = el("div");
  const bottomEl = el("div");
  root.append(topEl, playerEl, bottomEl);

  const els = {}; // live references updated by renderBottom (save button, dirty dot, seekbar…)

  buildPlayer(playerEl, player, () => chunk, els);
  renderTop();
  renderBottom();

  player.onUi((currentMs, playing) => updatePlayerUi(els, player, currentMs, playing));
  // prime the UI once (covers metadata already cached)
  updatePlayerUi(els, player, player.currentMs, player.playing);

  function renderTop() {
    const children = [buildHeader(jobId, idx, onExport), buildStrip(jobId, idx)];
    const warnings = buildWarnings();
    if (warnings) children.unshift(warnings);
    topEl.replaceChildren(...children);
  }

  function renderBottom() {
    bottomEl.replaceChildren(
      buildCueList(els),
      buildControls(jobId, idx, els, { onSave, onFinish }),
      buildHistory(),
    );
    refreshDirtyUi(els);
  }

  // ----- actions -----
  async function onSave() {
    if (!store.isDirty()) return;
    els.saveBtn.disabled = true;
    try {
      const fresh = await api.saveChunk(jobId, idx, store.edits());
      store.setChunk(fresh);
      store.syncJobChunk(fresh);
      renderTop();
      renderBottom();
      showToast("Saved.", "success");
    } catch (err) {
      showToast(errorMessage(err), "error");
      refreshDirtyUi(els);
    }
  }

  async function onFinish(finished) {
    try {
      const out = await api.setFinished(jobId, idx, finished);
      store.chunk.finished = out.finished;
      store.setChunkFinished(idx, out.finished);
      renderTop();
      renderBottom();
      if (out.all_finished) {
        showToast("All chunks finished — you can export the final SRT.", "success");
      }
    } catch (err) {
      showToast(errorMessage(err), "error");
      renderBottom();
    }
  }

  async function onExport() {
    try {
      const created = await api.exportJob(jobId);
      await store.refreshExports();
      renderTop();
      showToast(`Exported ${created.filename}`, "success");
    } catch (err) {
      showToast(errorMessage(err), "error");
    }
  }

  return function dispose() {
    setNavigationGuard(null);
    window.removeEventListener("beforeunload", beforeUnload);
    if (positionTimer) {
      clearTimeout(positionTimer);
      positionTimer = null;
    }
    player.dispose();
  };
}

// ------------------------------------------------------------- warnings

function buildWarnings() {
  const warnings = (store.job && store.job.warnings) || [];
  if (warnings.length === 0) return null;
  return el("div", { class: "warning-banner", role: "status" },
    el("strong", {}, "Heads up"),
    el("ul", {}, warnings.map((w) => el("li", {}, w))),
  );
}

// ------------------------------------------------------------- header

function buildHeader(jobId, idx, onExport) {
  const job = store.job;
  const exportControls = store.allFinished()
    ? el("button", { class: "btn btn-primary", onclick: onExport }, "Export final SRT")
    : el("span", { class: "muted" }, `${job.finished_count}/${job.chunk_count} chunks finished`);

  return el("header", { class: "editor-header" },
    el("div", { class: "editor-title" },
      el("a", { class: "btn btn-ghost", href: "#/" }, "← Jobs"),
      el("h1", {}, job.name),
      el("span", { class: "muted" }, `chunk ${idx + 1} / ${job.chunk_count}`),
      job.changed_count > 0
        ? el("span", { class: "badge badge-changed" }, `${job.changed_count} changed`)
        : null,
    ),
    el("div", { class: "editor-header-actions" },
      exportControls,
      buildExportsMenu(jobId),
    ),
  );
}

function buildExportsMenu(jobId) {
  const job = store.job;
  const items = (job.exports || []).map((exp) =>
    el("li", {},
      el("a", { href: exportDownloadUrl(jobId, exp.filename), download: exp.filename }, exp.filename),
      el("span", { class: "muted" }, fmtDateTime(exp.exported_at)),
      el("span", { class: "muted" }, `${exp.size} B`),
    ),
  );
  return el("details", { class: "exports-menu" },
    el("summary", { class: "muted" },
      job.exports && job.exports.length
        ? `Exports (${job.exports.length})`
        : "Downloads",
    ),
    el("ul", { class: "exports-list" },
      items.length ? items : el("li", { class: "muted" }, "No exports yet."),
      el("li", {},
        el("a", { href: workingSrtUrl(jobId), download: "" }, "Download current working copy (.srt)"),
      ),
    ),
  );
}

// ------------------------------------------------------------- chunk strip

function buildStrip(jobId, currentIdx) {
  const strip = el("div", { class: "chunk-strip", role: "tablist", "aria-label": "Chunks" });
  for (const chunk of store.job.chunks) {
    const classes = ["chunk-cell"];
    if (chunk.finished) classes.push("chunk-cell-finished");
    if (chunk.changed) classes.push("chunk-cell-changed");
    if (chunk.idx === currentIdx) classes.push("chunk-cell-current");
    strip.append(
      el("button", {
        class: classes.join(" "),
        title: `Chunk ${chunk.idx + 1}: ${fmtTime(chunk.start_ms)}–${fmtTime(chunk.end_ms)}` +
          `${chunk.finished ? " · finished" : ""}${chunk.changed ? " · changed" : ""}`,
        "aria-current": chunk.idx === currentIdx ? "true" : null,
        onclick: () => {
          if (chunk.idx !== currentIdx) navigate(`/jobs/${jobId}/chunks/${chunk.idx}`);
        },
      }),
    );
  }
  return strip;
}

// ------------------------------------------------------------- cue list

function buildCueList(els) {
  const chunk = store.chunk;
  if (chunk.cues.length === 0) {
    return el("div", { class: "empty-chunk" },
      el("p", {}, "No subtitles fall in this chunk."),
      el("p", { class: "muted" }, "Play the audio and listen for any speech that was never transcribed."),
    );
  }
  els.cueItems = new Map();
  const list = el("div", { class: "cue-list" });
  for (const cue of chunk.cues) {
    list.append(buildCueItem(cue, els));
  }
  return list;
}

function buildCueItem(cue, els) {
  const savedChanged = cue.current_text !== cue.original_text;
  const textarea = el("textarea", {
    class: "cue-text",
    rows: Math.max(2, (store.cueDraft(cue.cue_index).match(/\n/g) || []).length + 1),
    "aria-label": `Cue ${cue.srt_number} text`,
    oninput: (event) => {
      store.updateDraft(cue.cue_index, event.target.value);
      item.classList.toggle("cue-dirty", store.isCueDirty(cue));
      refreshDirtyUi(els);
    },
  });
  textarea.value = store.cueDraft(cue.cue_index);

  const item = el("div", { class: "cue-item" + (store.isCueDirty(cue) ? " cue-dirty" : "") },
    el("div", { class: "cue-timing" },
      el("span", {}, `#${cue.srt_number}`),
      el("span", {}, `${fmtTime(cue.start_ms)} → ${fmtTime(cue.end_ms)}`),
      savedChanged ? el("span", { class: "cue-changed-tag" }, "changed") : null,
    ),
    el("details", { class: "cue-original" },
      el("summary", {}, "Original"),
      el("div", {}, cue.original_text),
    ),
    textarea,
  );
  els.cueItems.set(cue.cue_index, item);
  return item;
}

// ------------------------------------------------------------- controls

function buildControls(jobId, idx, els, { onSave, onFinish }) {
  const job = store.job;
  const prev = el("button", {
    class: "btn",
    disabled: idx === 0,
    onclick: () => navigate(`/jobs/${jobId}/chunks/${idx - 1}`),
  }, "← Prev");
  const next = el("button", {
    class: "btn",
    disabled: idx >= job.chunk_count - 1,
    onclick: () => navigate(`/jobs/${jobId}/chunks/${idx + 1}`),
  }, "Next →");

  const jumpInput = el("input", {
    type: "number", min: 1, max: job.chunk_count, value: idx + 1,
    class: "jump-input", "aria-label": "Jump to chunk",
    onkeydown: (event) => {
      if (event.key === "Enter") doJump();
    },
  });
  function doJump() {
    const target = Number(jumpInput.value) - 1;
    if (Number.isInteger(target) && target >= 0 && target < job.chunk_count && target !== idx) {
      navigate(`/jobs/${jobId}/chunks/${target}`);
    } else {
      jumpInput.value = idx + 1;
    }
  }
  const jump = el("button", { class: "btn", onclick: doJump }, "Go");

  const dirtyDot = el("span", { class: "dirty-dot", title: "Unsaved changes", hidden: true }, "●");
  const saveBtn = el("button", { class: "btn btn-primary", onclick: onSave }, "Save");

  const finishCheckbox = el("input", {
    type: "checkbox",
    checked: store.chunk.finished,
    onchange: (event) => onFinish(event.target.checked),
  });
  const finishToggle = el("label", { class: "finish-toggle" }, finishCheckbox, "Finished");

  els.saveBtn = saveBtn;
  els.dirtyDot = dirtyDot;

  return el("div", { class: "editor-controls" },
    prev, next,
    el("span", { class: "jump-group" }, el("span", { class: "muted" }, "Chunk"), jumpInput, jump),
    el("span", { class: "spacer" }),
    dirtyDot,
    saveBtn,
    finishToggle,
  );
}

function refreshDirtyUi(els) {
  const dirty = store.isDirty();
  if (els.saveBtn) els.saveBtn.disabled = !dirty;
  if (els.dirtyDot) els.dirtyDot.hidden = !dirty;
}

// ------------------------------------------------------------- player UI

function buildPlayer(container, player, getChunk, els) {
  const playBtn = el("button", { class: "btn", onclick: () => player.toggle() }, "▶ Play");
  const replayBtn = el("button", { class: "btn", onclick: () => player.replay() }, "↺ Replay");
  const seekbar = el("input", {
    type: "range", class: "seekbar", min: 0, max: 1000, value: 0, step: 1,
    "aria-label": "Seek within chunk",
    oninput: (event) => {
      const chunk = getChunk();
      const frac = Number(event.target.value) / 1000;
      player.seekToMs(chunk.start_ms + frac * (player.stopMs - chunk.start_ms));
    },
  });
  const timeLabel = el("span", { class: "player-time" }, "00:00.000 / 00:00.000");

  els.playBtn = playBtn;
  els.seekbar = seekbar;
  els.timeLabel = timeLabel;

  const chunk = getChunk();
  const row = el("div", { class: "player-row" }, playBtn, replayBtn, seekbar, timeLabel);
  if (!player.hasAudio) {
    // The chunk lies entirely beyond the media's audio (pure trailing silence).
    seekbar.disabled = true;
    playBtn.disabled = true;
    replayBtn.disabled = true;
    container.replaceChildren(
      row,
      el("p", { class: "muted", style: "margin:.4rem 0 0" }, "No audio for this chunk (beyond the end of the media)."),
    );
  } else {
    container.replaceChildren(row);
  }
}

function updatePlayerUi(els, player, currentMs, playing) {
  if (els.playBtn) {
    els.playBtn.textContent = playing ? "⏸ Pause" : "▶ Play";
    els.playBtn.disabled = !player.hasAudio;
  }
  if (els.seekbar && !els.seekbar.matches(":active")) {
    const span = player.stopMs - player.startMs;
    els.seekbar.value = span > 0 ? Math.round(((currentMs - player.startMs) / span) * 1000) : 0;
  }
  if (els.timeLabel) {
    els.timeLabel.textContent = `${fmtTime(currentMs)} / ${fmtTime(player.stopMs)}`;
  }
}

// ------------------------------------------------------------- history

function buildHistory() {
  const events = store.chunk.history || [];
  const list = el("ul", { class: "history-list" });
  if (events.length === 0) {
    list.append(el("li", { class: "muted" }, "No changes recorded for this chunk yet."));
  }
  for (const event of events) {
    list.append(buildHistoryItem(event));
  }
  return el("details", { class: "history-panel", open: events.length > 0 },
    el("summary", {}, `History (${events.length})`),
    list,
  );
}

function buildHistoryItem(event) {
  const labels = {
    chunk_saved: "Saved",
    finish_set: "Marked finished",
    finish_unset: "Marked unfinished",
  };
  const children = [
    el("div", {},
      el("span", { class: "history-label" }, labels[event.type] || event.type),
      " ",
      el("span", { class: "history-ts" }, fmtDateTime(event.ts)),
    ),
  ];
  if (event.type === "chunk_saved" && event.payload) {
    const changes = event.payload.changes || [];
    if (changes.length === 0) {
      children.push(el("div", { class: "muted" }, "saved with no text changes"));
    } else {
      for (const change of changes) {
        children.push(
          el("div", { class: "history-diff" },
            el("span", { class: "muted" }, `#${change.cue_index}: `),
            el("span", { class: "history-old" }, JSON.stringify(change.old)),
            " → ",
            el("span", { class: "history-new" }, JSON.stringify(change.new)),
          ),
        );
      }
    }
  }
  return el("li", { class: "history-item" }, ...children);
}
