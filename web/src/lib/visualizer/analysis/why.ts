/** What the picture reacts to and why it isn't the sound itself, one plain sentence each. */
import type { Basis } from "./frame";
import type { SourceId, WhyCode } from "./sources/types";

export interface Why {
  source: SourceId | null;
  basis: Basis;
  /** What the picture reacts to now. */
  text: string;
  /** Why there's no live analysis; null while there is. */
  code: WhyCode | null;
  because: string | null;
}

const USES: Record<SourceId, string> = {
  live: "The picture follows the sound that plays here.",
  remote: "The picture follows what the playing device hears.",
  stored: "The picture follows Sonara’s stored analysis of this song, at the position that plays.",
  demo: "The picture follows a sample signal, not your music.",
};
const NOTHING = "There is nothing to follow right now, so the picture moves on its own.";

const BECAUSE: Record<WhyCode, string | null> = {
  embed: "The song plays as an embedded video, and browsers don’t give its sound to other pages.",
  device: "The song plays on another device.",
  elsewhere: "The sound doesn’t come from Sonara’s player, so it can’t be analysed here.",
  ios: "On iPhone and iPad live analysis needs “Equalizer, crossfades and volume normalization” in Settings → Playback (under “On this iPhone or iPad”), and the music then stops when the browser leaves the screen.",
  no_web_audio: "This browser doesn’t offer the Web Audio API.",
  not_started: "Live analysis begins with the first song that plays here.",
  silent: "Only silence arrives: this part of the song is silent, or the storage it comes from doesn’t let browsers analyse its files (CORS).",
  // The audio engine says what went wrong.
  failed: null,
  other: null,
};

/** `reason`: what the source itself says, used where no sentence of ours fits. */
export function explain(source: SourceId | null, basis: Basis, code: WhyCode | null, reason: string | null = null): Why {
  const stored = source === "remote" && basis === "stored";
  return {
    source,
    basis,
    text: !source || basis === "none" ? NOTHING : stored ? USES.stored : USES[source],
    code,
    because: code === null ? null : (BECAUSE[code] ?? reason),
  };
}
