import { API_BASE } from "@/lib/api/client";
import { CSRF_HEADER, getCsrfToken } from "@/lib/api/csrf";
import { ApiError, apiErrorFromResponse } from "@/lib/api/errors";
import type { Video } from "@/lib/api/types";

/** Uploads a video file (multipart) with progress; fetch can't report upload progress, so this uses XHR. */
export function uploadVideo(file: File, trackId: string | null, onProgress: (fraction: number) => void, signal?: AbortSignal): Promise<Video> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/videos/upload`);
    xhr.withCredentials = true;
    const token = getCsrfToken();
    if (token) xhr.setRequestHeader(CSRF_HEADER, token);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = xhr.responseText;
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as Video);
      else reject(apiErrorFromResponse(xhr.status, body, { get: (name) => xhr.getResponseHeader(name) }));
    };
    xhr.onerror = () => reject(new ApiError({ status: 0, code: "network_error", message: "The upload was interrupted. Check your connection and try again." }));
    xhr.onabort = () => reject(new ApiError({ status: 0, code: "aborted", message: "Upload cancelled." }));
    signal?.addEventListener("abort", () => xhr.abort(), { once: true });
    const form = new FormData();
    form.append("file", file);
    if (trackId) form.append("track_id", trackId);
    xhr.send(form);
  });
}
