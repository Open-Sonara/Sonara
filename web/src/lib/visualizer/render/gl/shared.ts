/** Textures every layer can read: the sound of this frame, the cover, and noise. Uploaded once per frame at most. */
import { applyBandMap, createBandMap, findTrigger, type BandMap } from "../../analysis/features";
import { MAX_HZ, MIN_HZ, type AnalysisFrame } from "../../analysis/frame";
import type { StageMedia } from "../types";
import { SHARED_SAMPLERS } from "./glsl";
import { blueNoise, NOISE_SIZE } from "./noise";
import type { GlScope } from "./scope";
import type { GlTexture } from "./targets";

export const AUDIO_WIDTH = 512;
/** Samples of the waveform row: about 21 ms at 48 kHz. */
const WAVE_SAMPLES = 1024;
/** The peak row falls this much per second. */
const PEAK_FALL = 0.35;

/** Another device or a stored analysis sends bands only: they are drawn as a smooth line. */
function fromBands(frame: AnalysisFrame, out: Float32Array): void {
  const { bands, lift } = frame;
  const last = bands.length - 1;
  for (let i = 0; i < out.length; i += 1) {
    const at = Math.max(0, Math.min(last, ((i + 0.5) / out.length) * bands.length - 0.5));
    const j = Math.floor(at);
    const value = bands[j] + (bands[Math.min(last, j + 1)] - bands[j]) * (at - j);
    out[i] = value > 0 ? Math.min(1, Math.max(0, value + lift)) : 0;
  }
}

export class SharedTextures {
  readonly audio: GlTexture;
  readonly noise: GlTexture;
  artwork: GlTexture;
  artworkAspect = 1;
  hasArtwork = false;
  /** One transparent texel, where there is nothing to show. */
  readonly empty: GlTexture;
  private readonly data = new Float32Array(AUDIO_WIDTH * 2 * 4);
  private readonly line = new Float32Array(AUDIO_WIDTH);
  private map: BandMap | null = null;
  private mapBins = 0;
  private mapRate = 0;
  private shown: StageMedia["artwork"] = null;
  private shownSize = 0;

  constructor(private readonly scope: GlScope) {
    this.audio = scope.texture({ width: AUDIO_WIDTH, height: 2, format: "rgba16f" }, this.data);
    this.noise = scope.texture({ width: NOISE_SIZE, height: NOISE_SIZE, format: "r8", wrap: "repeat", filter: "nearest" }, blueNoise());
    this.empty = scope.texture({ width: 1, height: 1 }, new Uint8Array(4));
    this.artwork = this.empty;
  }

  /** Row 0: levels by frequency (both, left, right, slow peak). Row 1: the waveform (both, left, right). */
  update(frame: AnalysisFrame, dt: number): void {
    const { data, line } = this;
    if (!this.map || this.mapBins !== frame.bins || this.mapRate !== frame.sampleRate) {
      this.map = createBandMap(AUDIO_WIDTH, frame.bins, frame.sampleRate, { from: MIN_HZ, to: MAX_HZ });
      this.mapBins = frame.bins;
      this.mapRate = frame.sampleRate;
    }
    for (let channel = 0; channel < 3; channel += 1) {
      if (!frame.hasSpectrum) fromBands(frame, line);
      else if (channel === 0) applyBandMap(this.map, frame.spectrum, line, frame.lift);
      else if (frame.hasStereo) applyBandMap(this.map, channel === 1 ? frame.spectrumL : frame.spectrumR, line, frame.lift);
      for (let i = 0; i < AUDIO_WIDTH; i += 1) data[i * 4 + channel] = line[i];
    }
    const fall = dt * PEAK_FALL;
    for (let at = 0; at < AUDIO_WIDTH * 4; at += 4) {
      const held = data[at + 3] - fall;
      data[at + 3] = data[at] > held ? data[at] : held;
    }
    const { waveform, waveformL, waveformR, hasWaveform } = frame;
    const samples = Math.min(WAVE_SAMPLES, waveform.length / 2);
    const start = hasWaveform ? findTrigger(waveform, samples) : 0;
    const step = samples / AUDIO_WIDTH;
    for (let i = 0; i < AUDIO_WIDTH; i += 1) {
      const at = (AUDIO_WIDTH + i) * 4;
      const from = start + Math.floor(i * step);
      data[at] = hasWaveform ? waveform[from] : 0;
      data[at + 1] = hasWaveform ? waveformL[from] : 0;
      data[at + 2] = hasWaveform ? waveformR[from] : 0;
    }
    this.scope.upload(this.audio, data);
  }

  setArtwork(artwork: StageMedia["artwork"], maxSize: number): void {
    if (artwork === this.shown && maxSize === this.shownSize) return;
    this.shown = artwork;
    this.shownSize = maxSize;
    if (this.artwork !== this.empty) this.scope.free(this.artwork);
    this.artwork = this.empty;
    this.artworkAspect = 1;
    this.hasArtwork = false;
    if (!artwork) return;
    try {
      this.artwork = this.scope.image(artwork, { maxSize, mipmaps: true });
      this.artworkAspect = this.artwork.width / this.artwork.height;
      this.hasArtwork = true;
    } catch {
      // A closed bitmap or one from another site: drawn without a cover.
    }
  }

  /** Puts everything on its unit. */
  bind(palette: GlTexture): void {
    this.put(SHARED_SAMPLERS.uAudio, this.audio);
    this.put(SHARED_SAMPLERS.uPaletteMap, palette);
    this.put(SHARED_SAMPLERS.uArtwork, this.artwork);
    this.put(SHARED_SAMPLERS.uNoise, this.noise);
  }

  private put(unit: number, texture: GlTexture): void {
    const { gl } = this.scope;
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, texture.handle);
  }
}
