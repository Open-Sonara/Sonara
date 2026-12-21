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

### Values in the list

- `flash` (0–1): how much a jump over the whole range changes the brightness of the whole picture. The accessibility floor is worked out from it, so be honest.
- `cost`: 100 is about what a mid-range computer can draw in Balanced at 1080p. Effects above 10 are left out in Low.
- `coverage` (0–1): how much of the picture the layer usually fills.
- `flashing`, `motion`: with default values and no connections.
- `rebuild`: parameters that start the layer again when edited (code, what is loaded). All others are read every frame.
- `animatable: false`: connections can't move it.
- `show_if`, `advanced`, `group`: for editors.

## Add a preset

`presets/<id>.ts` with `export default definePreset({ … })`, one line in `presets/index.ts`, then the export and `lab.mjs previews --preset <id>` for its picture in `public/visualizer/`. Only write what differs from the defaults. A test fails when `normalize` has to correct anything, when it has fewer than 3 or more than 6 controls, or when it is `strong`.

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

## Colors and coordinates

Colors are mixed as sRGB, premultiplied, in 16-bit float targets, with grain in the last pass against bands. Palettes and gradients are interpolated in OKLab. Positions run −1…1 from the center with y up; rotation is clockwise in degrees.

## 3D

A layer with `group: "3d"` in its spec gives the scene a camera: `render/gl3d/camera.ts` is loaded with the first such layer, and from then on every layer's `ctx.space` (`Space` in `render/types.ts`) holds view, projection, eye and field of view of the frame. Without one `ctx.space` is `undefined`.

- **World**: y up, the camera looks along −z, one unit is the camera's distance / 6. Everything is drawn into the layer's own target with `target.depth: true`; layers don't share depth.
- **Camera** (`scene.camera`, keys in `CAMERA_PARAMS`): `still`, `sway`, `orbit`, `fly` (7 units a second at speed 1), `curve` (`curveAt`, the same in GLSL as `CURVE_GLSL`), `dolly`; `fov` (of the shorter side, so tall pictures see as much across as wide ones see up), `distance`, `height`, `turn`, `tilt`, `speed`, `sway`, `shake`, `look` (pointer), `ease` (seconds every change glides). A new mode crossfades from where the camera is. Reduced motion: shake off, sway × 0.15, movement × 0.15² on top of the slower time, so the camera all but stands.
- **Text and pictures in space**: `ctx.space.plane(out, { x, y, z, yaw, pitch, roll, scale })` gives the matrix for a flat thing in picture units (1 = half the picture's height). At z = 0 without angles it is exactly where the 2D picture would be. It follows only the camera's small turns, so what is on it stays readable.
- **Kit** (`render/gl3d/`): `math.ts` (matrices into arrays you keep, `project`, `approach`, `drift`, `hash2` = GLSL `hash(vec2)`, `memo`/`renew` for cache checks without keys), `mesh.ts` (grid, box, sphere, torus, extrude, polygon; `segmentsFor(detail3d, …)`), `gpu.ts` (attribute locations, instances, `uploadMesh`, `drawMesh`, `solid`/`glowing` states), `light.ts` (`LIGHT_GLSL`: sun, sky and ground light, four point lights, GGX, fog into the environment, `rayAt`, `environment`; `Lights` fills it from the palette), `history.ts` (the spectrum of the last 128 moments as a texture).
- **Layers**: `terrain` (lines, land or points, the music's history as ridges, sun, water), `city`, `tunnel` (a tube along the curve), `objects` (solids in arrangements with materials, cover and floor), `particles3d` (up to 60 000, shared with the quality's particle budget). Each has a Canvas 2D version that keeps its idea and uses the same camera.
- **Scale with** `ctx.quality.detail3d` (segments, rows, passes) and `ctx.quality.particles`; turn multisampling on with `target.samples` only from Balanced up.

## Safety

- The flash limiter (`render/safety.ts`, `safety-gl.ts`) measures 32 × 18 areas. Where a larger area changes its brightness (or turns red) by 0.1 or more, back and forth, about three times a second, it lets the brightness change slowly only. `full` turns it off, on a person's own device and after a warning.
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
