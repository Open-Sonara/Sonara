/**
 * Sonara Visualizer (Phase 44, builder S3): the live wire for pages that show music played elsewhere (the display and
 * overlay pages) and for the engine's view on the player. contracts-live.md and `api-s3.md` describe it.
 *
 * This index brings the codec: import it only where the engine loads anyway. The shell uses `./player` (and through
 * it `./doorbell`), which load the rest when somebody follows. Not desktop-synced; no `next/*` imports.
 */
export * from "./protocol";
export { ServerClock, followClock, PING_BURST, PING_EVERY_MS, PING_GAP_MS } from "./clock";
export { readFrame, type FrameSink, type LiveFrame } from "./frames";
export { LiveSocket, retryDelay, type SocketFactory, type SocketLike, type SocketStatus, type Timers } from "./socket";
export { TabChannel, type ChannelFactory, type ChannelLike } from "./channel";
export { createTicker, type Ticker } from "./timer";
export { createSourceLink, type HubLike, type SourceLink, type SourceLinkOptions, type SourceStatus } from "./source-link";
export {
  CHANNEL_WAIT_MS,
  LATE_MS,
  createDisplayLink,
  createOverlayLink,
  type Beat,
  type DisplayLink,
  type DisplayLinkOptions,
  type OverlayLink,
  type OverlayLinkOptions,
  type Playback,
  type ReceiverLink,
  type ReceiverSnapshot,
} from "./display-link";
export { livePalette, livePreset, liveMode, liveReport, sharePageHub, startPlayerLive } from "./player";
