/** Dashboard view: create jobs, list them with live progress, open/retry/delete. */

import { api } from "./api.js";
import { navigate } from "./router.js";
import { el, errorMessage, fmtDateTime, showToast } from "./ui.js";

const POLL_MS = 1500;

export async function renderDashboard(root) {
  let disposed = false;
  let pollTimer = null;

  const jobList = el("div", { class: "job-list" }, el("p", { class: "muted" }, "Loading jobs…"));

  root.append(
    el("header", { class: "page-header" },
      el("h1", {}, "Verbatim"),
      el("p", { class: "muted" }, "Verify SRT transcriptions against their audio, chunk by chunk."),
    ),
    buildCreateCard(() => refresh()),
    el("section", { class: "section" },
      el("h2", {}, "Jobs"),
      jobList,
    ),
  );

  async function refresh() {
    let jobs;
    try {
      jobs = await api.listJobs();
    } catch (err) {
      if (!disposed) showToast(errorMessage(err), "error");
      return;
    }
    if (disposed) return;
    renderJobList(jobList, jobs, { onChanged: refresh });
    const anyProcessing = jobs.some((job) => job.status === "processing");
    if (anyProcessing && pollTimer === null) {
      pollTimer = setInterval(refresh, POLL_MS);
    } else if (!anyProcessing && pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  await refresh();

  return function dispose() {
    disposed = true;
    if (pollTimer !== null) clearInterval(pollTimer);
  };
}

function buildCreateCard(onCreated) {
  const srtInput = el("input", { type: "file", accept: ".srt", required: true, id: "new-srt" });
  const mediaInput = el("input", {
    type: "file",
    // .mkv/.avi often carry no MIME type in file pickers, so list extensions too
    accept: "video/*,audio/*,.mkv,.avi,.mov,.mp4,.mp3,.wav,.m4a,.flac,.ogg,.webm",
    required: true,
    id: "new-media",
  });
  const nameInput = el("input", { type: "text", placeholder: "defaults to the media filename", id: "new-name" });
  const windowInput = el("input", { type: "number", min: 5, max: 600, step: 1, value: 30, required: true, id: "new-window" });
  const submit = el("button", { class: "btn btn-primary", type: "submit" }, "Create job");

  const form = el("form", { class: "create-form", onsubmit: handleSubmit },
    el("div", { class: "form-grid" },
      field("Subtitles (.srt)", srtInput),
      field("Video / audio file", mediaInput),
      field("Job name (optional)", nameInput),
      field("Chunk length (seconds)", windowInput),
    ),
    el("div", { class: "form-actions" }, submit),
  );

  async function handleSubmit(event) {
    event.preventDefault();
    const windowSeconds = Number(windowInput.value);
    if (!Number.isInteger(windowSeconds) || windowSeconds < 5 || windowSeconds > 600) {
      showToast("Chunk length must be a whole number between 5 and 600 seconds.", "error");
      return;
    }
    const formData = new FormData();
    formData.append("srt", srtInput.files[0]);
    formData.append("media", mediaInput.files[0]);
    formData.append("name", nameInput.value.trim());
    formData.append("window_seconds", String(windowSeconds));

    submit.disabled = true;
    submit.textContent = "Uploading…";
    try {
      await api.createJob(formData);
      showToast("Job created — processing the media now.", "success");
      form.reset();
      windowInput.value = 30;
      onCreated();
    } catch (err) {
      showToast(errorMessage(err), "error");
    } finally {
      submit.disabled = false;
      submit.textContent = "Create job";
    }
  }

  return el("section", { class: "card create-card" },
    el("h2", {}, "New job"),
    el("p", { class: "muted" },
      "Upload one SRT and its source media. The timeline is divided into chunks ",
      "of roughly the chosen length, snapped so no subtitle is ever split."),
    form,
  );
}

function field(labelText, input) {
  return el("label", { class: "field", for: input.id },
    el("span", { class: "field-label" }, labelText),
    input,
  );
}

function renderJobList(container, jobs, { onChanged }) {
  container.replaceChildren();
  if (jobs.length === 0) {
    container.append(el("p", { class: "muted" }, "No jobs yet — create one above."));
    return;
  }
  for (const job of jobs) {
    container.append(jobCard(job, onChanged));
  }
}

function jobCard(job, onChanged) {
  const finished = job.finished_count;
  const total = job.chunk_count;
  const percent = total > 0 ? Math.round((finished / total) * 100) : 0;
  const allFinished = total > 0 && finished === total;

  const open = el("button", {
    class: "btn",
    disabled: job.status !== "ready",
    title: job.status !== "ready" ? "Available once processing has finished" : "Open the editor",
    onclick: () => navigate(`/jobs/${job.id}`),
  }, "Open");

  const retry = job.status === "error"
    ? el("button", { class: "btn", onclick: handleRetry }, "Retry")
    : null;

  const remove = el("button", {
    class: "btn btn-danger",
    disabled: job.status === "processing",
    title: job.status === "processing" ? "Cannot delete while processing" : "Delete this job and all its data",
    onclick: handleDelete,
  }, "Delete");

  async function handleRetry() {
    retry.disabled = true;
    try {
      await api.reprocessJob(job.id);
      showToast("Reprocessing started.", "success");
    } catch (err) {
      showToast(errorMessage(err), "error");
    }
    onChanged();
  }

  async function handleDelete() {
    const confirmed = window.confirm(
      `Delete job "${job.name}"?\n\nThis removes its files, edits, and full history. ` +
      "The files you originally uploaded elsewhere on disk are not affected.");
    if (!confirmed) return;
    remove.disabled = true;
    try {
      await api.deleteJob(job.id);
      showToast("Job deleted.", "success");
    } catch (err) {
      showToast(errorMessage(err), "error");
    }
    onChanged();
  }

  return el("article", { class: "card job-card", dataset: { jobId: job.id } },
    el("div", { class: "job-card-head" },
      el("h3", { class: "job-name" }, job.name),
      statusPill(job.status),
    ),
    el("p", { class: "muted job-meta" },
      `${job.cue_count} cues · window ${Math.round(job.window_ms / 1000)}s · created ${fmtDateTime(job.created_at)}`,
    ),
    job.status === "error" && job.error
      ? el("p", { class: "job-error" }, job.error)
      : null,
    job.status === "ready"
      ? el("div", { class: "progress-row" },
          el("div", { class: "progress" },
            el("div", { class: "progress-fill" + (allFinished ? " progress-done" : ""), style: `width:${percent}%` }),
          ),
          el("span", { class: "muted" }, `${finished}/${total} finished`),
          job.changed_count > 0
            ? el("span", { class: "badge badge-changed" }, `${job.changed_count} changed`)
            : null,
          job.exported ? el("span", { class: "badge badge-exported" }, "exported") : null,
        )
      : null,
    el("div", { class: "job-actions" }, open, retry, remove),
  );
}

function statusPill(status) {
  const labels = { processing: "processing…", ready: "ready", error: "error" };
  return el("span", { class: `pill pill-${status}` }, labels[status] || status);
}
