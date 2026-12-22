/**
 * Sonara Visualizer (Phase 44): the small chip that says what the picture rests on, in words: "Live", "Live from
 * Kitchen", "From stored analysis", "Not reacting: …", "Lighter picture". Pure, so it's tested by itself; the
 * sentences are what people read. Simulated motion is never called analysis (decisions §0.2).
 * Not desktop-synced; no `next/*` imports.
 */
import type { VizBasis, VizStageState } from "./player";

export interface VizChipText {
  /** `live` and `stored` react to the music; `quiet` doesn't; `warning`: a preset was stopped. */
  tone: "live" | "stored" | "quiet" | "warning";
  /** Short, on the chip. */
  label: string;
  /** One or two sentences behind it. */
  detail: string;
  /** What helps, when something does: "Try again" (the stopped preset) or nothing. */
  action: "retry" | null;
}

/** What the picture rests on, as the chip says it. */
export function chipText(basis: VizBasis | null, stage: VizStageState | null): VizChipText {
  if (stage?.state === "stopped")
    return { tone: "warning", label: "Lighter picture", detail: stage.reason ?? "This preset stopped. A lighter picture runs instead.", action: "retry" };
  if (!basis || stage?.state === "starting" || stage?.state === "empty") return { tone: "quiet", label: "Starting", detail: "The picture is being prepared. The music isn’t affected.", action: null };
  const beats = basis.beats === "estimated" ? " Beats and tempo are estimated." : "";
  const delay = basis.delayClamped
    ? " The picture can’t be shown earlier than the sound reaches the analysis."
    : basis.delayMs >= 20
      ? ` The picture waits ${Math.round(basis.delayMs)} ms so that it meets the sound from your speakers.`
      : "";
  if (!basis.playing) return { tone: "quiet", label: "Nothing plays", detail: "The picture rests. It follows the music as soon as something plays.", action: null };
  switch (basis.kind) {
    case "live":
      if (basis.silent) return { tone: "quiet", label: "Not reacting: no sound", detail: "Live analysis has heard nothing for a few seconds. The picture moves calmly until there is sound.", action: null };
      return { tone: "live", label: "Live", detail: `The picture follows the sound this browser plays.${delay}${beats}`, action: null };
    case "remote":
      return { tone: "live", label: basis.device ? `Live from ${basis.device}` : "Live from another device", detail: `The device that plays sends what it hears.${beats}`, action: null };
    case "stored":
      return {
        tone: "stored",
        label: "From stored analysis",
        detail: `${basis.reason ? `${basis.reason} ` : ""}The picture follows the server’s analysis of the file instead.${beats}`,
        action: null,
      };
    default:
      return { tone: "quiet", label: `Not reacting: ${shortWhy(basis)}`, detail: noneDetail(basis), action: null };
  }
}

function shortWhy(basis: VizBasis): string {
  switch (basis.why) {
    case "embed":
      return "video player";
    case "device":
    case "elsewhere":
      return basis.device ? `plays on ${basis.device}` : "plays elsewhere";
    case "ios":
      return "no sound processing";
    case "no_web_audio":
      return "no Web Audio";
    case "not_started":
      return "press play";
    default:
      return "no analysis";
  }
}

function noneDetail(basis: VizBasis): string {
  const rest = "The picture moves calmly with the song’s position, artwork and lyrics, but not with the sound.";
  switch (basis.why) {
    case "embed":
      return `The music video plays in its own player, whose sound can’t be analysed, and there is no stored analysis of this song. ${rest} To have it react, go back to the audio.`;
    case "device":
    case "elsewhere":
      return `${basis.device ? `The music plays on ${basis.device}` : "The music plays on another device"}, which doesn’t send what it hears, and there is no stored analysis of this song. ${rest} To have it react live, play the music on this device.`;
    case "not_started":
      return `Live analysis starts with the first song played in this tab. ${rest} Press play to start it.`;
    case "ios":
      return `${basis.reason ?? "This browser gives pages no access to the sound it plays."} ${rest} With stored analysis switched on for the server, the picture follows the song’s file instead.`;
    case "no_web_audio":
      return `${basis.reason ?? "This browser has no Web Audio."} ${rest} A current browser reacts live.`;
    default:
      return `${basis.reason ?? "There is no analysis of this song here."} ${rest}`;
  }
}
