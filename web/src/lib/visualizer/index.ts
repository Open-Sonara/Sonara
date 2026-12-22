/**
 * Sonara Visualizer: what the app uses. See web/docs/VISUALIZER.md.
 *
 * Import this with `import("@/lib/visualizer")`, never at the top of a file that loads with the app: nothing of it is
 * there until somebody opens a visualizer. For settings and forms the small files are enough (`render/quality`,
 * `render/safety-settings`, `scene/types`, `scene/catalog`).
 */
export { AnalysisHub, MAX_OFFSET_MS, type HubOptions, type HubStatus, type Subscription } from "./analysis/hub";
export type { AnalysisFrame, Basis } from "./analysis/frame";
export type { AnalysisNeeds, AnalysisSource, Clock, SourceId, WhyCode } from "./analysis/sources/types";
export { explain, type Why } from "./analysis/why";
export { createDemoSource } from "./analysis/sources/demo";
export { createLiveSource } from "./analysis/sources/live";
export { createStoredSource } from "./analysis/sources/stored";
export { createFollowClock, createRemoteSource, type Playback } from "./analysis/sources/remote";

export { createStage, NO_MEDIA, Stage, type ShowOptions, type ShowResult, type StageEnv, type StageOptions, type StageState, type StageStats, type StageStatus } from "./render/stage";
export { capabilities, suggestedProfile, type Capabilities } from "./render/capabilities";
export { PROFILE_LIST, PROFILES, QUALITY_LIMITS, qualityOf, type ProfileId, type QualitySettings } from "./render/quality";
export { cleanSafety, DEFAULT_SAFETY, type SafetySettings } from "./render/safety-settings";
export { captureSize, MAX_CAPTURE, type CaptureOptions } from "./render/capture";
export { Watchdog } from "./render/watchdog";
export { windowTicker } from "./render/ticker";
export type { StageMedia, StageProblem } from "./render/types";

export { CATALOG } from "./scene/catalog";
export { accessibilityFloor, type Floor } from "./scene/floor";
export { linkMappings, linkOn, linksOf, withLink } from "./scene/links";
export type { LayerLink } from "./scene/definitions";
export { normalize, normalizeTimeline, type NormalizeError } from "./scene/normalize";
export type { Backend, Note, PaletteSpec, PresetDocument, Scene, TimelineDocument } from "./scene/types";

export { BUILTIN, DEFAULT_PRESET, loadBuiltin } from "./presets/index";
