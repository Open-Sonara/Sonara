import type { ProbeResult } from "@/lib/storage/location-display";

/**
 * Loads a URL in a hidden audio element and reports what happened: loaded, blocked by the page's Content Security
 * Policy (seen through the `securitypolicyviolation` event), failed, or timed out. With `crossOrigin` the bucket must
 * also allow this site through CORS. The element is never attached to the page and never plays.
 */
export function probeAudio(url: string, { crossOrigin = false, timeoutMs = 15_000 }: { crossOrigin?: boolean; timeoutMs?: number } = {}): Promise<ProbeResult> {
  return new Promise((resolve) => {
    const audio = document.createElement("audio");
    audio.preload = "metadata";
    audio.muted = true;
    if (crossOrigin) audio.crossOrigin = "anonymous";
    let origin = "";
    try {
      origin = new URL(url).origin;
    } catch {
      resolve("error");
      return;
    }
    let settled = false;
    let errorTimer: number | undefined;
    const finish = (result: ProbeResult) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      window.clearTimeout(errorTimer);
      document.removeEventListener("securitypolicyviolation", onViolation);
      audio.removeEventListener("loadedmetadata", onLoaded);
      audio.removeEventListener("error", onError);
      audio.removeAttribute("src");
      audio.load();
      resolve(result);
    };
    const onViolation = (event: SecurityPolicyViolationEvent) => {
      if (event.blockedURI && (event.blockedURI.startsWith(origin) || url.startsWith(event.blockedURI))) finish("csp");
    };
    const onLoaded = () => finish("ok");
    // The violation event can arrive just after the error: give it a moment so a CSP block is named as such.
    const onError = () => {
      errorTimer = window.setTimeout(() => finish("error"), 150);
    };
    const timer = window.setTimeout(() => finish("timeout"), timeoutMs);
    document.addEventListener("securitypolicyviolation", onViolation);
    audio.addEventListener("loadedmetadata", onLoaded);
    audio.addEventListener("error", onError);
    audio.src = url;
    audio.load();
  });
}
