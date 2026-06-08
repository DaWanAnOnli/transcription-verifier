/** Fetch wrappers for the Verbatim API. All errors become ApiError{status, detail}. */

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail || `HTTP ${status}`;
  }
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (err) {
    throw new ApiError(0, "Network error — is the server running?");
  }
  if (response.status === 204) return null;
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json().catch(() => null)
    : null;
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    if (body && body.detail) {
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    }
    throw new ApiError(response.status, detail);
  }
  return body;
}

const json = (method, payload) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(payload),
});

export const api = {
  // jobs
  listJobs: () => request("/api/jobs"),
  getJob: (id) => request(`/api/jobs/${id}`),
  createJob: (formData) => request("/api/jobs", { method: "POST", body: formData }),
  deleteJob: (id) => request(`/api/jobs/${id}`, { method: "DELETE" }),
  reprocessJob: (id) => request(`/api/jobs/${id}/reprocess`, { method: "POST" }),
  // chunks / editing
  getChunk: (id, idx) => request(`/api/jobs/${id}/chunks/${idx}`),
  saveChunk: (id, idx, cues) => request(`/api/jobs/${id}/chunks/${idx}`, json("PUT", { cues })),
  setFinished: (id, idx, finished) =>
    request(`/api/jobs/${id}/chunks/${idx}/finished`, json("PUT", { finished })),
  setPosition: (id, chunkIndex) =>
    request(`/api/jobs/${id}/position`, json("PUT", { chunk_index: chunkIndex })),
  // export / history
  exportJob: (id) => request(`/api/jobs/${id}/export`, { method: "POST" }),
  listExports: (id) => request(`/api/jobs/${id}/exports`),
  listEvents: (id, params = {}) => {
    const query = new URLSearchParams(params).toString();
    return request(`/api/jobs/${id}/events${query ? "?" + query : ""}`);
  },
};

export const audioUrl = (id) => `/api/jobs/${id}/audio`;
export const exportDownloadUrl = (id, filename) =>
  `/api/jobs/${id}/exports/${encodeURIComponent(filename)}`;
export const workingSrtUrl = (id) => `/api/jobs/${id}/working.srt`;
