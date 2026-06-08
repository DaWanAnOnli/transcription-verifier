/** Editor view — placeholder. The full chunk editor ships in milestone M5. */

import { el } from "./ui.js";

export async function renderEditor(root, params) {
  root.append(
    el("section", { class: "card", style: "margin-top:2rem" },
      el("h2", {}, "Chunk editor"),
      el("p", { class: "muted" },
        `Job ${params.id}, chunk ${params.idx} — the editor UI ships in milestone M5.`),
      el("p", {}, el("a", { href: "#/" }, "← Back to jobs")),
    ),
  );
  return () => {};
}
