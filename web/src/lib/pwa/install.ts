/** What installing Sonara as an app looks like in this browser. */
export type InstallState =
  /** Already running as an installed app. */
  | "installed"
  /** The browser offered an install prompt (Chromium browsers). */
  | "prompt"
  /** iPhone/iPad Safari: no prompt, but "Add to Home Screen" works. */
  | "ios"
  /** Nothing to offer (Firefox desktop, insecure contexts, already dismissed…). */
  | "unavailable";

export interface InstallEnv {
  standalone: boolean;
  hasPrompt: boolean;
  userAgent: string;
  maxTouchPoints: number;
  secure: boolean;
}

export function isIosSafari(userAgent: string, maxTouchPoints: number): boolean {
  const ios = /iPhone|iPad|iPod/.test(userAgent) || (/Macintosh/.test(userAgent) && maxTouchPoints > 1);
  // Other iOS browsers (CriOS, FxiOS, EdgiOS) can add to the home screen too since iOS 16.4, but the steps differ; Safari's are documented.
  return ios && /Safari\//.test(userAgent) && !/CriOS|FxiOS|EdgiOS/.test(userAgent);
}

export function installState(env: InstallEnv): InstallState {
  if (env.standalone) return "installed";
  if (!env.secure) return "unavailable";
  if (env.hasPrompt) return "prompt";
  if (isIosSafari(env.userAgent, env.maxTouchPoints)) return "ios";
  return "unavailable";
}
