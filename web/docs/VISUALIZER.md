# Visualizer engine

What draws the pictures of Sonara Visualizer: `src/lib/visualizer`. Plain TypeScript without React, `next/*`, stores or requests, so the website, displays, overlays and the desktop app can use the same folder. No library for graphics: WebGL 2 with a Canvas 2D version and a lightweight picture behind it.

```ts
const { AnalysisHub, createLiveSource, createStage, loadBuiltin } = await import("@/lib/visualizer");

const hub = new AnalysisHub({ clock, sources: [createLiveSource()] });
const stage = createStage(element, { hub, quality: "balanced", onStatus });
await stage.show(await loadBuiltin("aurora"), { ref: "builtin:aurora", deliberate: true });
// …
stage.dispose();
hub.dispose();
```

Always load it with `import()`. Nothing of it may be in a page's first download, and no frame, timer or analysis runs while nobody looks.

## Rules

- **Playback comes first.** The engine listens behind the player's bus (`lib/player/analysis-tap.ts`) and never creates, plays, pauses, seeks or mutes anything there. Whatever fails here stays here.
- **It says what a picture rests on.** `frame.basis` is `measured`, `stored`, `simulated` or `none`; beats, tempo and sections are `estimated`. A sample signal is never shown as analysis.
- **Presets are data.** Everything from outside goes through `normalize`. No text runs as JavaScript, nothing is loaded because a preset names an address, and shader code is only ever given to the shader compiler.
- **Every picture ends in the safety pass.** It holds back flashing whatever the preset does.
- **Everything is let go.** After `dispose()` no GL object, listener or timer is left.

`imports.test.ts` checks what can be checked of this: allowed imports, no loops outside `ticker.ts`, no network, no `eval`.

## Folders

| Folder | |
|--------|---|
| `analysis/` | From sound to one `AnalysisFrame` per moment. `hub.ts` runs only while somebody subscribes and picks the source: `live` (Web Audio), `remote` (another device), `stored` (the server's analysis of the file), `demo` (made-up song for the lab and previews) |
| `scene/` | The preset format: types, parameter lists, `normalize`, migration, palettes, connections (`mapping.ts`), node graph, timelines, the accessibility floor, the catalog |
| `render/` | `stage.ts` (what the app talks to), `run.ts` (a scene while it runs), three compositors (`compositor-gl`, `compositor-2d`, `lite`), quality, flash limiter, watchdog, pictures. `render/gl/` is the small WebGL kit |
| `layers/`, `effects/`, `transitions/`, `presets/` | What there is to see. One folder or file each, and one line in `index.ts` |

A frame: the hub fills the analysis frame, the stage applies the person's intensity and motion settings, `run.step` moves timeline, graph and connections, every layer gets `update(ctx)` and draws into its own target, the compositor blends them with masks and effects, the transition mixes two scenes, the safety pass writes the canvas.

## Add a layer

1. `layers/<type>/spec.ts`: a parameter list and a `LayerEntry`. This file is in the first download of the engine, so labels and help are short and it imports only `scene/`.

   ```ts
   import type { LayerEntry, LayerSpec } from "../../scene/definitions";
   import { gradient, number } from "../../scene/schema";

   export const PARAMS = [
     number("size", "Size", 0.5, 0, 1, { flash: 0.4 }),
     number("speed", "Speed", 1, 0, 3, { unit: "×" }),
     gradient("colors", "Colors", ["palette:0", "palette:1"]),
   ] as const;

   export const ripples: LayerEntry = {
     spec: {
       type: "ripples", label: "Ripples", help: "Rings that spread from the center", group: "geometry",
       backends: ["webgl2"], flashing: "none", motion: "low", cost: 15, coverage: 0.6, params: PARAMS,
     } satisfies LayerSpec<typeof PARAMS>,
     needs: () => ({ levels: true }),
     load: () => import("./layer"),
   };
   ```

2. `layers/<type>/layer.ts`: exports `create(env)`. A layer that is one shader:

   ```ts
   import { shaderLayer } from "../../render/gl/shader-layer";
   import type { PARAMS } from "./spec";

   export const { create } = shaderLayer<typeof PARAMS>({
     fragment: `
   vec4 draw(vec2 uv) {
     float d = length(centered(uv));
     float ring = 0.5 + 0.5 * cos(d * 24.0 - uPhase * 3.0);
     vec4 c = pick(u_colors, d);
     return c * ring * (1.0 - smoothstep(0.0, u_size * 2.0, d)) * (0.4 + 0.6 * uBass);
   }`,
   });
   ```

   Anything else returns a `LayerInstance` (`render/types.ts`) with `drawGl` or `draw2d`. A layer that draws in 2D works in both backends.
3. One line in `layers/index.ts`, under its heading.
4. `node scripts/visualizer-lab/export-catalog.mjs`: writes the catalog for the server. A test fails until it's done.
5. Look at it: `node scripts/visualizer-lab/lab.mjs shot --file my-preset.json`.

An effect is the same in `effects/<type>/{spec,effect}.ts`. A transition is a GLSL function `vec4 transition(vec2 uv, float t)` and a Canvas 2D version in `transitions/<id>.ts`.

### Effects

Most effects are a fragment shader over the picture: `passEffect({ fragment, active?, flat? })` in `render/effect-pass.ts` makes the module. The fragment defines `vec4 effect(vec2 uv)` and reads the picture with `source(uv)` (`sourceMirrored(uv)` past the edges); the effect's parameters arrive as `u_<key>`, `uPhase` runs with a parameter `speed`. `active(params)` says when it does nothing at all (amount 0), so it costs nothing then. `flat` is the Canvas 2D version; `flatEffect` gives it `Scratch` (canvases kept between frames, `get` cleared, `keep` as left) and `softCopy` (a blur by halving, which Canvas 2D can do quickly everywhere). Effects with passes of their own (bloom, blur, light rays, echo) write an `EffectInstance` by hand. Quality decides what runs: Low keeps effects up to cost 10, Battery and Minimal none.

### Transitions

`transitions/<id>.ts` exports `fragment` (`vec4 transition(vec2 uv, float t)` with `from(uv)`, `to(uv)`, the palette and the cover) and `draw2d(ctx, from, to, t, size, scene)`: `t` is eased already, `scene` (`TransitionScene`) has the palette, the cover and a seed that changes with each transition. `draw2d` leaves the context as it found it. On Battery, Minimal and Low the old scene is frozen into a still picture, so two scenes never draw at once; with reduced motion every transition is a fade of 1–1.5 s.

`stage.show(doc, { transition, at })`: `at: "beat"` waits for the next beat (at most `BEAT_WAIT_S`, nothing when paused) and stretches the transition to whole beats (`onBeats`); `at: "track"` waits until the song changes (`TRACK_WAIT_S` at most). A later `show` replaces one that waits.

### Values in the list

- `flash` (0–1): how much a jump over the whole range changes the brightness of the whole picture. The accessibility floor is worked out from it, so be honest.
- `cost`: 100 is about what a mid-range computer can draw in Balanced at 1080p. Effects above 10 are left out in Low.
- `coverage` (0–1): how much of the picture the layer usually fills.
- `flashing`, `motion`: with default values and no connections.
- `rebuild`: parameters that start the layer again when edited (code, what is loaded). All others are read every frame.
- `animatable: false`: connections can't move it.
- `show_if`, `advanced`, `group`: for editors.

## Add a preset

`presets/<id>.ts` with `export default definePreset({ … })`, one line in `presets/index.ts`, then the export and `lab.mjs previews --preset <id>` for its picture in `public/visualizer/` (the second: `preview-times.mjs`). Only write what differs from the defaults. A test fails when `normalize` has to correct anything, when it has fewer than 3 or more than 6 controls, or when it is `strong`. A preset whose picture needs WebGL brings a `fallback` scene for Canvas 2D. Look at it without sound (`--signal silence`: calm, but not frozen), with light, dark and no cover, with the cover's colors (`--palette artwork`), on a phone (`--size 360x640`) and on the processor (`--software --quality minimal`), and `bench` it: "limiter on" 0 %.

## Shaders

The body defines `vec4 draw(vec2 uv)`: `uv` runs 0–1 from the bottom left, the result is premultiplied sRGB. `render/gl/glsl.ts` puts the header in front:

| | |
|---|---|
| Time | `uTime`, `uDelta` (visual seconds), `uPhase` (runs with the parameter `speed`), `uFrame`, `uPosition`, `uDuration`, `uPlaying` |
| Sound | `uBass`, `uMid`, `uTreble`, `uEnergy`, `uPeak`, `uLoudness`, `uCentroid`, `uBalance`, `uWidth`, `uFlux`, `uBeat` and `uOnset` (1 at the moment, falling), `uBeatPhase`, `uBpm` |
| Sound over frequency and time | `spectrum(x)`, `spectrumLR(x)`, `spectrumPeak(x)`, `wave(x)`, `waveLR(x)`, x 0–1 |
| Colors | `palette(t)` (a ring), `ramp(t)` (first to last), `uPalette[6]`, `uPaletteCount`, `uBackground`, `uInk` (text) |
| Cover | `artwork(uv)`, `uHasArtwork`, `uArtworkAspect` |
| Parameters | `u_<key>`: float, int (place in a choice), vec4 (color), sampler for `pick()` (gradient) or `picture()` (image, with `u_<key>_size`) |
| Person and device | `uIntensity`, `uMotion` (less with reduced motion: multiply shaking and zooming by it), `uDetail` (multiplies steps of loops), `uPixelRatio`, `uResolution`, `uPointer` (x, y, pressed, active) |
| Helpers | `centered`, `turned`, `hash`, `hash1`, `hash2`, `noise`, `fbm`, `premul`, `over`, `luma`, `edge`, `grain`, `jitter`, `PI`, `TAU` |

These names are part of the preset format: presets with code of their own rely on them. They can be added to, not changed.

### Code of one's own (the layer `shader`)

The layer `shader` takes a whole program in its parameter `code` and tells by itself what kind it is: a `mainImage` is Shadertoy (`formats/shadertoy.ts`), a leading `/*{ JSON }*/` is ISF (`formats/isf.ts`), anything else is Sonara's own, as above (`vec4 draw(vec2 uv)`). On top of the header:

- `band(i)` (32 bands, 0–1), `decay(seconds)` (what is left of something after this frame), `previous(uv)` (this picture one frame ago).
- `#pragma pass <name> <size>` … `#pragma pass main`: up to four passes; each reads the others and its own last frame as `uniform sampler2D <name>`. `#pragma common` holds what all passes share. `#pragma vertex <columns> <rows>` with `vec4 place(vec2 uv)` draws a grid of triangles; `vData` goes from there to `draw`.
- Values the code asks for: `uniform float twist; // "Twist" 0..4 = 1.5`. Also `int` (a range, or choices `A | B | C = 1`), `bool`, `vec2`, `vec3`/`vec4` colors (`= palette:1`, `= #ff8800`), `sampler2D` gradients and pictures (`= cover`). They become controls; the document keeps them in the layer's fixed places (`p1`–`p12` as 0–1, `color_a`–`color_d`, `colors`, `image`, `image_b`), so a preset stays data the server can check. `@p3` at the end of the comment keeps a value in its place when others are added in front. At most 16.
- Shadertoy: `iTime`, `iResolution`, `iMouse`, `iFrame`, `iDate`, `iChannel0–3` (`#pragma iChannel1 audio | cover | noise | image | last | none | <pass>`; without one: sound, the cover, noise, noise). ISF: inputs become values, `audio`/`audioFFT` the sound, `PASSES` passes, `IMG_NORM_PIXEL` and the like work.
- Checked before compiling (`scene/shader-check.ts`): no loops without an end in Sonara's own (foreign code gets a guard), no names of GLSL's reserved words, bounded arrays, a size measured on small pictures first (`layers/shader/probe.ts`): code too heavy for the device is drawn at less resolution, down to a quarter, or refused with the reason. Shader text never goes into logs or events.

Presets made of code use `presets/code.ts`: `codeLayer(id, code)` reads the declared values and gives the layer with their start values, `path(name)`, `move(source, name, min, max)` and `target(name, min, max)` in the code's own units. Read the levels through connections (they have attack and release) rather than `uBass` and the like directly when they move a large part of the picture: the raw values change every frame and the limiter would rightly hold them back.

## Colors and coordinates

Colors are mixed as sRGB, premultiplied, in 16-bit float targets, with grain in the last pass against bands. Palettes and gradients are interpolated in OKLab. Positions run −1…1 from the center with y up; rotation is clockwise in degrees.

## Safety

- The flash limiter (`render/safety.ts`, `safety-gl.ts`) measures 32 × 18 areas. Where a larger area changes its brightness (or turns red) by 0.1 or more, back and forth, about three times a second, it lets the brightness change slowly only. Red is `(R − G − B) × 1.6` in linear light; it is cut off at 0 only after mixing, because the red of a mix of red and blue falls twice as fast as the mix. Each cell keeps what the strictest of its neighbors needs where the picture reads the cells smoothly, or the edge of a held area would flash. In Canvas 2D the held picture is mixed in screen values, and the limiter works out its mix for that.
- `reduced`: every area changes by at most 0.3 per second, flashing or not, so nothing reaches a flash at all. `full` turns the limiter off, on a person's own device and after a warning. Displays (`StageOptions.shared`), overlays (transparent stages) and recordings (`stage.stream()`, while its video is live) keep it whatever the person chose (`seenByOthers`).
- `node scripts/visualizer-lab/safety.mjs [--quick]` is the proof: pictures that flash on purpose at 2–15 Hz (whole, a quarter, red against blue), in both backends, as overlay, display, recording and during transitions, are read back from the canvas and counted by a checker of their own (WCAG 2.2's definitions). It fails with more than 3 flashes in a second, or any with `reduced`, and compares the built-in presets with and without the limiter.
- A preset that sets it off looks held back. `lab.mjs bench` has a column "limiter on"; it must be 0 % for everything that comes with Sonara. The usual reason is something bright that falls back to nothing between two hits: let it fall slower.
- `accessibilityFloor` works out the least a preset must say about flashing and motion. The server does the same; both are held to `server/tests/data/visualizer_floor.json`. Change the rule in all three places together.
- Reduced motion: time runs at 0.35, `ctx.motion` is 0.15, transitions fade, and a wild preset nobody asked for is one still picture.

## Budgets

| | |
|---|---|
| Engine without layers, compositors and presets | 70 KB gzip (`lab.mjs size`) |
| Main thread | 4 ms per frame, 1080p, Balanced |
| Memory | No new objects per frame in layers and effects |
| Left after `dispose()` | Nothing |

## The lab

`node scripts/visualizer-lab/lab.mjs help` (from `web/`). It bundles the engine, opens it in Playwright's Chromium without a server and moves the clock by hand, so the same second always gives the same picture.

```bash
node scripts/visualizer-lab/lab.mjs shot --preset aurora --at 5,9,30 --size 360x640
node scripts/visualizer-lab/lab.mjs sheet --cover light --palette artwork
node scripts/visualizer-lab/lab.mjs bench --backend webgl2,canvas2d --quality balanced --where
node scripts/visualizer-lab/lab.mjs shot --file x.json --signal silence --set layers.a.params.size=0.9
```

Pictures go to `visualizer-lab-out/` (not in git). `--software` draws on the processor, as a computer without a graphics card does.

Tests use strict stand-ins for the contexts (`render/testing.ts`): a NaN, a texture read while it's drawn into, or an object that is not freed fails them. `new StageBench()` is a stage on a clock the test moves.
