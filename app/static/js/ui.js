/** Tiny DOM + formatting helpers. All user-controlled text goes through
 *  textContent (never innerHTML), so job names/cue text can't inject markup. */

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function showToast(message, kind = "info", durationMs = 4000) {
  const host = document.getElementById("toasts");
  if (!host) return;
  const toast = el("div", { class: `toast toast-${kind}`, role: "status" }, message);
  host.append(toast);
  setTimeout(() => {
    toast.classList.add("toast-out");
    setTimeout(() => toast.remove(), 300);
  }, durationMs);
}

export function fmtDateTime(iso) {
  try {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString();
  } catch {
    return iso;
  }
}

/** 3_661_007 -> "01:01:01.007" (hours omitted when zero) */
export function fmtTime(ms) {
  if (!Number.isFinite(ms) || ms < 0) ms = 0;
  const hours = Math.floor(ms / 3_600_000);
  const minutes = Math.floor((ms % 3_600_000) / 60_000);
  const seconds = Math.floor((ms % 60_000) / 1000);
  const milli = Math.floor(ms % 1000);
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  const mmm = String(milli).padStart(3, "0");
  return hours > 0 ? `${String(hours).padStart(2, "0")}:${mm}:${ss}.${mmm}` : `${mm}:${ss}.${mmm}`;
}

export function errorMessage(err) {
  if (err && err.detail) return err.detail;
  if (err && err.message) return err.message;
  return "Something went wrong";
}
