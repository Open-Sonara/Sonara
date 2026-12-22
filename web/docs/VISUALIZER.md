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

## In the player

The website shows the engine through one session per page (`lib/viz-app/session.ts`, loaded by `loadVizSession()` the first time somebody opens a picture): one stage that moves between the full-screen player's view, immersive, ambient, a preview on another page and the settings' test without starting again, one hub for the page (`pageHub()`, lent to the live link), the preset chosen by the person, the server's pick, a collection or the device's order, and the person's and the device's settings. `lib/viz-app/player.ts` is the light part every page may import (`openViz`, `closeViz`, `chooseVizPreset`, the store with what shows and what it rests on); `<VizSurface place="preview" />` shows the player's picture on a page. The player's preset controls offer only `stage.controls` (fewer on the simpler scene without WebGL 2, none on the lightweight picture). The song's timeline (U4's `TimelinePlayback`, prepared for the queue ahead) goes to `stage.setTimeline`; its preset comes after the person's choice and before rules, collections and the default, its colors over a rule's. The view's camera button opens "Save a picture or clip" with `captureSource()`, and "About this picture" offers the song's timelines for this time and the timelines page. A rule's mode acts only on a picture that is open: `ambient` moves it there (and back with a song the rule doesn't fit), `video` lets the song's music video take its place where the player's video handoff can take over while the song plays on, and the picture comes back when the video closes. Collections that switch on beats or at quiet parts count them on the song's stored analysis (asked for only then), and their changes, like a timeline's, land on a beat when the song's beats are known; without an analysis they switch with the song. Palettes "by the song's genre" read the song's genres and "from the playlist or collection that plays" `GET /visualizer/palette` for the album, artist, playlist, collection or Blend, for the person's colors, a rule's and a workflow's alike. A rule's or a theme's transition comes by name and gets the catalog's length. A module's visualizer (a custom component with the target `visualizer`) starts from the gallery's "Module visualizers" (`startModule`, through the third starter of `provideStarter`; `chooseVizModule` from the player): the session holds it like the person's choice of a preset (`module:<module id>:<component id>`, a ref only the page knows; rules, collections and the song's timeline don't take its place), the stage rests under it (`stage.pause()`, the preset stays loaded) and the place the picture is drawn in shows the module's `ComponentFrame`, which gets the page's analysis through `lib/modules/analysis-feed.ts` (without the waveform unless `privacy.waveform_to_apps` allows it). Live messages and reports carry `preset_ref: null` for it. Choosing a preset, or a workflow's preset, brings the stage back at once; the module going away (switched off, or custom components off in the person's appearance settings) lets the usual order choose again, with a sentence. Nothing of a module's frame can be saved as a picture or clip. `e2e/visualizer-player.spec.ts` proves playback first with real audio: Ultra, a preset whose shader doesn't compile, a lost graphics context and a two-second stall of the main thread while songs go on gapless and with a crossfade, and a picture saved from it.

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
- `links`: ready-made connections an editor offers as one switch each ("Bass → size"). `withLink` (`scene/links.ts`) writes them into the scene as ordinary connections, so presets never depend on them.
- `software: false`: too heavy where WebGL is drawn by the processor (`caps.software`). There the preset's `fallback` scene is drawn, if it has one.
- `show_if`, `advanced`, `group`: for editors.

## The song, its words and its pictures

What a page shows besides the sound goes in through `stage.setMedia(partial)`: `track`, `next` (the song after it), `artwork` (decoded; same address, same object), `artworkUrl`, `lyrics`, `video` (the page's own `<video>`, read only), `fonts` (real family lists), `insets` (shares of the picture the page covers: text, covers and videos keep out, backgrounds don't) and `image(id)`. The pages make them with `lib/viz-app/media.ts` (`stageLyrics`, `stageFonts`, `besideVideo`, `ambientInsets`), `palette.ts` (`personPalette`, `paletteInputs`, `coverColors`, `lockPalette`), `dress.ts` (the person's title, lyrics and still covers on any preset) and `lib/videos/video-picture.ts` (which video the page shows; an embedded player never gets a picture over it).

Layers that show text and covers build on `layers/shared/`:

| | |
|---|---|
| `place.ts` | Regions for the places of `scene/words.ts`, without the insets; halves side by side or one above the other |
| `type.ts` | Setting text in rows for any script: even rows, right-to-left runs, Chinese and Japanese between characters, where each word stands |
| `words.ts`, `painter.ts` | A text drawn once in white, then moved, colored, filled word by word, blurred or lit, the same in both backends (`paintedLayer`) |
| `ink.ts` | Colors of text that can be read on the palette's ground (`readable`), sung words that stand out (`apart`), `Seen` to notice changes without allocating |
| `cover.ts` | Covers as textures shared per context, soft copies, `exposure` so light and dark covers end up equally bright, `CoverTurn` for changes |
| `fallback-cover.ts` | A calm picture for songs without a cover, always the same for the same song, without letters |
| `plane.ts` | A flat thing in space seen by a camera in front of the picture (lyrics "in space") |
| `parallax.ts` | `Viewpoint`: the pointer on the picture or a slow wander, the same for every layer at the same moment. The cover's `parallax` moves it against the viewpoint by `NEAR_SHIFT`, the blurred cover's by `FAR_SHIFT` (about a fifth), so the two show depth; reduced motion all but stops it |

`ctx.wall` is real time, also while the picture stands still (text that comes and goes); `ctx.dt` stops. A stage at rest looks every 400 ms whether the position moved (a seek while paused) or a layer's `outdated()` says it shows something that isn't true any more (a clock), and draws once.
### Bars, lines and meters

`layers/shared/` is the kit of the spectrum and waveform layers, for any layer that draws bars or lines: `shapes.ts` describes them as lists of numbers (`Boxes`, `Path`, `Ground`), `shapes-gl.ts` and `shapes-2d.ts` draw the same lists, so both backends look alike. `afterglow.ts` keeps a fading picture (`Afterglow` with a float target, `Afterglow2d` on a canvas, where eight bits leave a faint veil at long afterglows). `layers/spectrogram/history.ts` keeps the last seconds of a spectrum as a texture of columns, written one column at a time with `GlScope.patch`. `shapes-2d.ts` hands the canvas whole quarter pixels (a number that isn't whole becomes an object on its way into the canvas, in every call) and draws the glow of a long line with at most 240 points; where the quality has no effects (Minimal), 2D layers leave out glow and reflections, which cost most on a processor.

Frequency ranges: a mapping with the source `band` reads its own range in Hz. `scene/ranges.ts` gives editors a layer's ranges (`rangesOf`: a spectrum's whole range and its colored ranges, or the usual ones) and makes a connection from one of them to a number (`connect`).

Meters (`layers/meters/`) keep to their standards: a VU needle reaches 99 % of a step in 300 ms and overshoots by 1–1.5 %, the peak meter falls by so many dB a second, 0 dBFS is a full-scale sine. Numbers are only written where they are true: with "Set to the level of the song" the VU scale has none. Without the waveform (stored or remote analysis) left and right are worked out from level, balance and width.

## Where the analysis comes from

The hub tries `live`, then `remote`, then `stored`; `demo` only when forced. A source that gives nothing (a video plays elsewhere, iOS without Web Audio, a context that never started, or all zeros for two seconds while music plays) gives way to the next, and `hub.why()` (`analysis/why.ts`) says why in a sentence with a code. Smoothing is by time, not by frames: the same at 24 and 144 frames a second, and `analysisOf(quality)` gives each profile its FFT size, rate and smoothing.

## The lightweight picture

`render/lite.ts` has no canvas: the cover, the title and 24 bars that change only their CSS transform, over a gradient of the preset's colors that turns slowly. With the backend "auto" it is chosen for Battery saver and where neither WebGL 2 nor WebGL works on a graphics card (`liteReason`); `stage.status.lite` then says why. A backend the person chose is always tried first.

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

## MilkDrop presets

`formats/milkdrop.ts` and `formats/butterchurn.ts` turn a `.milk` file (MilkDrop 1 and 2) or a preset of the packs converted for Butterchurn (JSON) into a preset with one `milkdrop` layer. The original text is that layer's `preset` parameter, and the export gives it back unchanged. Reading, equations and shaders are in `formats/milk/`, the drawing in `layers/milkdrop/`.

- Equations become functions over one `Float64Array` per pool (`program.ts`). Each writes its result into a place of that array instead of returning it, so no number is wrapped into an object. A frame has 3 million steps, buffers only take the pages that are written (32 MB in all), and every value written is a finite number.
- Shaders (HLSL of ps_2 and ps_3, or the GLSL of the converted packs) are translated to GLSL ES 3.00 by `formats/milk/shader/`, with limits for size, loops and textures. What can't be translated is left out, and the import says so: `compatibility` is `full`, `partly` or `none`.
- Inside the layer MilkDrop's own conventions apply: per-pixel y counts from the top, wave and shape y from the bottom; `bass`, `mid` and `treb` are relative to their own average (1 is as usual) and never mixed with Sonara's 0–1 values; x / 0 is 0, in shaders too, as on Direct3D 9.
- The feedback runs in `rgb10a2` targets (`scope.pingPong({ format: "rgb10a2" })`): nearer to the 8 bits presets were made with than 16-bit floats, with less banding than 8 bits.
- Pictures a preset names aren't loaded. The cover stands in until somebody chooses pictures with the image controls.

## 3D

A layer with `group: "3d"` in its spec gives the scene a camera: `render/gl3d/camera.ts` is loaded with the first such layer, and from then on every layer's `ctx.space` (`Space` in `render/types.ts`) holds view, projection, eye and field of view of the frame. Without one `ctx.space` is `undefined`.

- **World**: y up, the camera looks along −z, one unit is the camera's distance / 6. Everything is drawn into the layer's own target with `target.depth: true`; layers don't share depth.
- **Camera** (`scene.camera`, keys in `CAMERA_PARAMS`): `still`, `sway`, `orbit`, `fly` (7 units a second at speed 1), `curve` (`curveAt`, the same in GLSL as `CURVE_GLSL`), `dolly`; `fov` (of the shorter side, so tall pictures see as much across as wide ones see up), `distance` (on a tall picture `still`, `sway`, `orbit` and `dolly`, which look at the middle, step back by up to 1.6 × so what stands there fits across), `height`, `turn`, `tilt`, `speed`, `sway`, `shake`, `look` (pointer), `ease` (seconds every change glides). A new mode crossfades from where the camera is. Reduced motion: shake off, sway × 0.15, movement × 0.15² on top of the slower time, so the camera all but stands.
- **Text and pictures in space**: `ctx.space.plane(out, { x, y, z, yaw, pitch, roll, scale })` gives the matrix for a flat thing in picture units (1 = half the picture's height). At z = 0 without angles it is exactly where the 2D picture would be. It follows only the camera's small turns, so what is on it stays readable.
- **Kit** (`render/gl3d/`): `math.ts` (matrices into arrays you keep, `project`, `approach`, `drift`, `hash2` = GLSL `hash(vec2)`, `memo`/`renew` for cache checks without keys), `mesh.ts` (grid, box, sphere, torus, extrude, polygon; `segmentsFor(detail3d, …)`), `gpu.ts` (attribute locations, instances, `uploadMesh`, `drawMesh`, `solid`/`glowing` states), `light.ts` (`LIGHT_GLSL`: sun, sky and ground light, four point lights, GGX, fog into the environment, `rayAt`, `environment`; `Lights` fills it from the palette), `history.ts` (the spectrum of the last 128 moments as a texture).
- **Layers**: `terrain` (lines, land or points, the music's history as ridges, sun, water), `city`, `tunnel` (a tube along the curve), `objects` (solids in arrangements with materials, cover and floor), `particles3d` (up to 60 000, shared with the quality's particle budget). Each has a Canvas 2D version that keeps its idea and uses the same camera.
- **Scale with** `ctx.quality.detail3d` (segments, rows, passes) and `ctx.quality.particles`; turn multisampling on with `target.samples` only from Balanced up.

## Safety

- The flash limiter (`render/safety.ts`, `safety-gl.ts`; its settings in `safety-settings.ts`, so that the stage doesn't carry the 2D model) looks at the picture as 128 × 72 parts, 4 × 4 in each of 32 × 18 cells, and counts flashes as WCAG does: the area flashing at the same time, in a neighborhood of 11 × 7 cells (about a 10° field). Each part follows its own turns of 0.1 or more (luminance, and red as `(R − G − B) × 1.6` in linear light). A neighborhood flashes when its mean moves by at least 18 % of the size of the turns its parts just made that way, as that much of it flashing would; parts of it flashing against each other count too (much of it beginning to turn up and much down in the same moment, a cell counting when 12 of its 16 parts begin a turn together). Lines that only move change little of a neighborhood's mean against the size of their parts' turns, so a fine grid sweeping by is left alone, while a pattern of any fineness flashing together is held. About three flashes a second make it hot, and then it lets the brightness change slowly only. Red is cut off at 0 only after mixing, because the red of a mix of red and blue falls twice as fast as the mix. Each cell keeps what the strictest of its neighbors needs where the picture reads the cells smoothly, or the edge of a held area would flash. In Canvas 2D the picture is halved down to the parts (one step would skip pixels and see thin lines flicker), the held picture is mixed in screen values, and the limiter works out its mix for that.
- `reduced`: every area changes by at most 0.3 per second, flashing or not, so nothing reaches a flash at all. `full` turns the limiter off, on a person's own device and after a warning. Displays (`StageOptions.shared`), overlays (transparent stages) and recordings (`stage.stream()`, while its video is live) keep it whatever the person chose (`seenByOthers`).
- `node scripts/visualizer-lab/safety.mjs [--quick]` is the proof: pictures that flash on purpose at 2–15 Hz (whole, a quarter, red against blue), in both backends, as overlay, display, recording and during transitions, are read back from the canvas and counted by a checker of their own (WCAG 2.2's definitions). It fails with more than 3 flashes in a second, or any with `reduced`, when a fine grid that only moves comes out changed at all, or when thick moving lines flashing together aren't held; then it compares the built-in presets with and without the limiter.
- A preset that sets it off looks held back. `lab.mjs bench` has a column "limiter on" (the share of 12 seconds in which the reference model, run on the finished picture, would hold back); it must be 0 % for everything that comes with Sonara. The usual reason is something bright that falls back to nothing between two hits: let it fall slower.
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
node scripts/visualizer-lab/lab.mjs sheet --preset spectrum --signal nothing --stored
```

`--signal` takes the made-up song (default), `silence`, `nothing` (no analysis at all), `sweep`, `clicks`, the pieces of `analysis/testing.ts` (`floor`, `waltz`, `ambient` …) or an audio file; `--stored` turns it into the server's analysis of a file, without waveform and stereo.

Pictures go to `visualizer-lab-out/` (not in git). `--software` draws on the processor, as a computer without a graphics card does. `--lyrics words|lines|plain|rtl|cjk|gaps|estimated|none` chooses the sample song's words, `--video` gives it a made-up video, `--change 8 --next dark` starts the next song at second 8 with a dark cover.


Tests use strict stand-ins for the contexts (`render/testing.ts`): a NaN, a texture read while it's drawn into, or an object that is not freed fails them. `new StageBench()` is a stage on a clock the test moves.

## The editor

`/visualizer/edit/[ref]` (`new`, `new?from=<ref>`) is `components/visualizer/editor/`, its pure parts `lib/viz-app/editor/`. It writes no list of layers, effects or parameters of its own: the layer picker comes from `CATALOG`, the inspector from each layer's `ParamSpec`s (`group` makes a section, `advanced` folds it under "More settings", `animatable` adds "React to music"), effects from `EFFECTS`, the camera from `CAMERA_PARAMS`, nodes from `NODES`. A new layer with complete specs appears in the editor without a change there. The field for a spec goes by its `type`: numbers get a slider and a box, `color` a picker, `gradient` stops on a bar, `image` the person's pictures with an upload, `band` a range on a live spectrum, `code` the code editor.

- The scene format (`scene/*`) is in the editor page's first download; the drawing (`render/*`) comes with `import()` when the preview starts, and the node canvas (`@xyflow/react`) when the Nodes tab opens.
- The preview shows each change through `stage.show`, which runs `normalize` like everywhere else; a kept draft is normalized when it's brought back. The server checks the document again on save, and `lib/viz-app/editor/fields.ts` places its 422 field paths next to their fields.
- Shader code of an imported preset, one from a template or a module, or one that isn't the person's is compiled only after "Run" (`codeWaits`). `planShader` gives the dialect, the declared values (`p1`…`p12`) and problems by the person's own line numbers.
- Drafts stay in this browser (`lib/viz-app/editor/draft.ts`) until saved or discarded; a save carries the version it started from, and a 409 asks whether to keep the changes as a copy or take the saved one.
