import { definePreset } from "./define";

/**
 * Written for Sonara in the language of MilkDrop presets. Calm on purpose: everything the music moves follows the
 * slow averages (`bass_att`, `mid_att`) and is capped, and the picture never jumps.
 */
const PRESET = `MILKDROP_PRESET_VERSION=201
PSVERSION=2
PSVERSION_WARP=0
PSVERSION_COMP=2
[preset00]
fDecay=0.972
fGammaAdj=1.5
bTexWrap=0
nWaveMode=0
fWaveAlpha=0
zoom=1.005
warp=0.12
fWarpScale=1.6
fWarpAnimSpeed=0.5
ob_size=0
ib_size=0
wavecode_0_enabled=1
wavecode_0_samples=360
wavecode_0_bDrawThick=1
wavecode_0_bAdditive=1
wavecode_0_smoothing=0.7
wavecode_0_a=0.5
wave_0_per_frame1=t1 = 0.17 + 0.035*min(bass_att, 2);
wave_0_per_frame2=r = 0.62 + 0.3*sin(time*0.13); g = 0.5 + 0.3*sin(time*0.17 + 2); b = 0.7 + 0.28*sin(time*0.11 + 4);
wave_0_per_point1=turn = sample*6.28318; k = t1*(1 + 0.1*value1);
wave_0_per_point2=x = 0.5 + k*cos(turn)/aspecty; y = 0.5 + k*sin(turn)/aspectx;
wavecode_1_enabled=1
wavecode_1_samples=240
wavecode_1_bAdditive=1
wavecode_1_a=0.3
wave_1_per_frame1=t2 = time*0.21; t3 = time*0.17; t4 = 0.3 + 0.04*min(mid_att, 2);
wave_1_per_point1=turn = sample*6.28318; x = 0.5 + t4*sin(turn*2 + t2)/aspecty; y = 0.5 + t4*sin(turn*3 + t3)/aspectx;
wave_1_per_point2=r = 0.35 + 0.45*sample; g = 0.45; b = 1 - 0.45*sample;
per_frame_1=rot = 0.003 + 0.004*sin(time*0.07);
per_frame_2=zoom = 1.003 + 0.004*min(mid_att, 2);
per_pixel_1=rot = rot + 0.006*(1 - min(rad, 1));
per_pixel_2=zoom = zoom + 0.005*rad*sin(ang*2 + time*0.15);
comp_1=\`shader_body
comp_2=\`{
comp_3=\`    float3 glow = GetBlur1(uv) * 0.8 + GetBlur2(uv) * 0.5;
comp_4=\`    ret = (GetPixel(uv) * 1.3 + glow) * (0.9 + 0.2 * hue_shader);
comp_5=\`    ret = 1 - exp(-ret * 1.4);
comp_6=\`}
`;

export default definePreset({
  name: "Feedback",
  description: "Rings of light that turn slowly into a vortex of their own trails. The bass lets them breathe, the sound itself shapes their edge.",
  category: "abstract",
  tags: ["calm", "trails", "milkdrop"],
  palette: { colors: ["#4fd1c5", "#7f5af0", "#f25f8a", "#ffd166"], background: "#05060d", text: "#f4f5ff" },
  layers: [{ id: "milk", type: "milkdrop", params: { preset: PRESET, speed: 1, reaction: 1, brightness: 1, tint: 0.55 } }],
  controls: [
    { label: "Movement", targets: [{ path: "layers.milk.params.speed", min: 0.25, max: 1.75 }] },
    { label: "Reaction to the music", targets: [{ path: "layers.milk.params.reaction", min: 0, max: 2 }] },
    { label: "Brightness", targets: [{ path: "layers.milk.params.brightness", min: 0.4, max: 1.6 }] },
    { label: "Colors of the palette", targets: [{ path: "layers.milk.params.tint", min: 0, max: 1 }] },
  ],
  fallback: {
    layers: [
      { id: "ground", type: "gradient", params: { shape: "radial", brightness: 0.35, spread: 0.4, speed: 0.2, colors: [{ at: 0, color: "palette:1" }, { at: 1, color: "palette:bg" }] } },
      { id: "lines", type: "spectrum", transform: { scale: 0.6 }, params: { bars: 48, gap: 0.6, height: 0.45, base: "center", colors: [{ at: 0, color: "palette:0" }, { at: 1, color: "palette:2" }] } },
    ],
  },
});
