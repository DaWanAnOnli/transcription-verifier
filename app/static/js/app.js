/** App bootstrap: routes + view mounting. */

import { renderDashboard } from "./dashboard.js";
import { renderEditor } from "./editor.js";
import { defineRoute, navigate, startRouter } from "./router.js";
import { store } from "./store.js";
import { el, errorMessage, showToast } from "./ui.js";

defineRoute("/", "dashboard");
defineRoute("/jobs/:id", "job");
defineRoute("/jobs/:id/chunks/:idx", "editor");

const root = document.getElementById("app");
let disposeView = null;

startRouter(async (route) => {
  if (disposeView) {
    try {
      disposeView();
    } catch {
      /* view cleanup must never block navigation */
    }
    disposeView = null;
  }
  root.replaceChildren();

  try {
    if (route.name === "dashboard") {
      disposeView = await renderDashboard(root);
    } else if (route.name === "job") {
      await redirectToLastPosition(route.params.id);
    } else if (route.name === "editor") {
      disposeView = await renderEditor(root, route.params);
    } else {
      navigate("/");
    }
  } catch (err) {
    showToast(errorMessage(err), "error");
    root.replaceChildren(
      el("section", { class: "card", style: "margin-top:2rem" },
        el("p", {}, "Could not load this view."),
        el("p", { class: "muted" }, errorMessage(err)),
        el("p", {}, el("a", { href: "#/" }, "← Back to jobs")),
      ),
    );
  }
});

/** #/jobs/:id resumes at the job's persisted last position.
 *  Entering a job force-refreshes the cached JobDetail so re-opening a job
 *  (in the same SPA session) never shows stale finished/changed/export state;
 *  chunk-to-chunk navigation within the editor then reuses that cache. */
async function redirectToLastPosition(jobId) {
  const job = await store.loadJob(jobId, { force: true });
  if (job.status !== "ready") {
    showToast(
      job.status === "processing"
        ? "This job is still processing."
        : "This job failed to process — retry it from the dashboard.",
      "error",
    );
    navigate("/");
    return;
  }
  navigate(`/jobs/${jobId}/chunks/${job.last_chunk_index}`);
}
