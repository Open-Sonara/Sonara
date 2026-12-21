/**
 * MilkDrop presets written for Sonara's tests, each for a few features of the format. All of them are original; none is
 * taken from a pack. Shader lines start with a backtick, as in real files.
 */

/** A file as Windows writes it. */
const crlf = (...lines: string[]): string => `${lines.join("\r\n")}\r\n`;
const lf = (...lines: string[]): string => `${lines.join("\n")}\n`;
const V2 = ["MILKDROP_PRESET_VERSION=201", "PSVERSION=2", "PSVERSION_WARP=2", "PSVERSION_COMP=2", "[preset00]"];

export const MILK = {
  /** Version 1, CRLF, keys in any case, comments, the basic wave. */
  basicWave: crlf(
    "[preset00]",
    "fRating=3.000000",
    "fGammaAdj=1.500000",
    "fDecay=0.950000",
    "nWaveMode=2",
    "bAdditiveWaves=1",
    "bWaveThick=1",
    "BMAXIMIZEWAVECOLOR=1",
    "fWaveAlpha=0.800000",
    "fWaveScale=1.200000",
    "fWaveSmoothing=0.600000",
    "fWaveParam=0.100000",
    "zoom=1.020000",
    "rot=0.010000",
    "warp=0.200000",
    "wave_r=0.4",
    "wave_g=0.8",
    "wave_b=1.0",
    "// a whole line of comment",
    "per_frame_1=wave_r = 0.5 + 0.4*sin(time*1.3); // and one at the end",
    "per_frame_2=wave_g = 0.5 + 0.4*sin(time*0.7);",
    "per_frame_3=rot = rot + 0.02*(bass - 1);",
  ),

  /** Everything the mesh can do, from the per-frame equations, and motion vectors. */
  motion: lf(
    "[preset00]",
    "fDecay=0.97",
    "zoom=1.0",
    "fZoomExponent=1.2",
    "nMotionVectorsX=16",
    "nMotionVectorsY=12",
    "mv_l=1.5",
    "mv_r=0.9",
    "mv_g=0.6",
    "mv_b=0.2",
    "mv_a=0.4",
    "per_frame_1=zoom = 1 + 0.03*sin(time*0.5);",
    "per_frame_2=rot = 0.02*cos(time*0.3);",
    "per_frame_3=cx = 0.5 + 0.1*sin(time*0.2); cy = 0.5 + 0.1*cos(time*0.25);",
    "per_frame_4=dx = 0.002*sin(time); dy = -0.002;",
    "per_frame_5=sx = 1.01; sy = 0.99; warp = 0.5 + 0.5*mid_att;",
  ),

  /** Per-vertex equations: a different zoom and turn for every point of the mesh. */
  mesh: lf(
    "[preset00]",
    "fDecay=0.96",
    "nWaveMode=0",
    "per_pixel_1=zoom = 1 + 0.05*(1 - rad);",
    "per_pixel_2=rot = 0.03*sin(ang*3 + time);",
    "per_pixel_3=dx = 0.003*sin(y*20 + time); dy = 0.003*cos(x*20 - time);",
    "per_pixel_4=sx = 1 + 0.01*above(x, 0.5);",
  ),

  /** Custom waves: the spectrum with its own points, dots, and t1–t8 from the start. */
  customWaves: lf(
    "[preset00]",
    "fDecay=0.9",
    "wavecode_0_enabled=1",
    "wavecode_0_samples=256",
    "wavecode_0_bSpectrum=1",
    "wavecode_0_bDrawThick=1",
    "wavecode_0_bAdditive=1",
    "wavecode_0_scaling=1.5",
    "wavecode_0_smoothing=0.3",
    "wavecode_0_r=1",
    "wavecode_0_g=0.5",
    "wavecode_0_b=0.2",
    "wavecode_0_a=0.9",
    "wave_0_init1=t1 = 0.25;",
    "wave_0_per_frame1=t2 = t1 + 0.1*sin(time);",
    "wave_0_per_point1=x = sample; y = t2 + value1*0.3;",
    "wave_0_per_point2=r = sample; b = 1 - sample;",
    "wavecode_1_enabled=1",
    "wavecode_1_samples=100",
    "wavecode_1_bUseDots=1",
    "wavecode_1_sep=20",
    "wave_1_per_point1=angle = sample*6.2832; x = 0.5 + 0.3*cos(angle)*(1 + value1); y = 0.5 + 0.3*sin(angle)*(1 + value2);",
  ),

  /** Shapes: copies with `instance`, a textured one, borders, additive. */
  shapes: lf(
    "[preset00]",
    "fDecay=0.93",
    "shapecode_0_enabled=1",
    "shapecode_0_sides=6",
    "shapecode_0_num_inst=5",
    "shapecode_0_rad=0.08",
    "shapecode_0_additive=1",
    "shapecode_0_r=1",
    "shapecode_0_g=0.3",
    "shapecode_0_b=0.1",
    "shapecode_0_a=0.8",
    "shapecode_0_a2=0",
    "shapecode_0_border_a=0.6",
    "shapecode_0_thickOutline=1",
    "shape_0_per_frame1=x = 0.5 + 0.3*cos(instance*1.2566 + time*0.4);",
    "shape_0_per_frame2=y = 0.5 + 0.3*sin(instance*1.2566 + time*0.4); ang = time + instance;",
    "shapecode_1_enabled=1",
    "shapecode_1_sides=40",
    "shapecode_1_textured=1",
    "shapecode_1_rad=0.25",
    "shapecode_1_tex_zoom=1.4",
    "shapecode_1_tex_ang=0.2",
    "shapecode_1_a=1",
    "shapecode_1_a2=1",
    "shapecode_1_border_a=0",
    "shape_1_per_frame1=tex_ang = time*0.1;",
  ),

  /** Borders, a darker middle, gamma and the four switches of the screen. */
  borders: lf(
    "[preset00]",
    "fGammaAdj=1.8",
    "bDarkenCenter=1",
    "bBrighten=1",
    "bDarken=0",
    "bSolarize=1",
    "bInvert=0",
    "ob_size=0.02",
    "ob_r=0.9",
    "ob_g=0.2",
    "ob_b=0.4",
    "ob_a=0.7",
    "ib_size=0.01",
    "ib_r=0.1",
    "ib_g=0.7",
    "ib_b=0.9",
    "ib_a=0.5",
    "per_frame_1=ob_a = 0.4 + 0.3*sin(time*2);",
    "per_frame_2=invert = above(sin(time*0.25), 0.9);",
  ),

  /** q1–q32 from the start to every frame, and on to the mesh, waves and shapes. */
  qValues: lf(
    "[preset00]",
    "per_frame_init_1=q1 = 0.5; start = 3;",
    "per_frame_1=q2 = q1 + 0.25; counter = counter + 1; q3 = counter; start = start + 1; q4 = start;",
    "per_pixel_1=zoom = 1 + q2*0.01; q5 = q5 + 1;",
    "wavecode_0_enabled=1",
    "wavecode_0_samples=8",
    "wave_0_per_frame1=r = q1; t1 = t1 + 1;",
    "wave_0_per_point1=x = q2*sample; y = 0.5;",
    "shapecode_0_enabled=1",
    "shape_0_init1=t3 = 7;",
    "shape_0_per_frame1=q1 = 99; x = 0.5 + 0.01*t3;",
  ),

  /** Loops, `while`, both buffers and the helpers for them. */
  loops: lf(
    "[preset00]",
    "per_frame_init_1=n = 0; loop(10, megabuf(n) = n*n; n += 1);",
    "per_frame_1=sum = 0; i = 0; loop(10, sum += megabuf(i); i += 1); q1 = sum;",
    "per_frame_2=k = 0; while(exec2(k += 1, k < 50)); q2 = k;",
    "per_frame_3=gmegabuf(1000) = 4; memset(2000, 7, 3); memcpy(3000, 2000, 3); q3 = gmegabuf(1000) + megabuf(3002);",
    "per_frame_4=j = 0; loop(5, j = j + 2); q4 = j; reg07 = 12; q5 = reg07;",
  ),

  /** The functions and operators of the language. */
  functions: lf(
    "[preset00]",
    "per_frame_1=a1 = sigmoid(0, 1); a2 = band(3, 0); a3 = bor(0, 2); a4 = bnot(0); a5 = 7 % 3;",
    "per_frame_2=a6 = 6 | 9; a7 = 6 & 3; a8 = equal(2, 2.000001); a9 = above(3, 2) + below(3, 2);",
    "per_frame_3=b1 = sqr(-3); b2 = sqrt(-16); b3 = invsqrt(4); b4 = pow(2, 10); b5 = sign(-0.2);",
    "per_frame_4=b6 = min(3, -1) + max(3, -1); b7 = int(-2.7); b8 = floor(-2.5) + ceil(2.1); b9 = abs(-4);",
    "per_frame_5=c1 = if(above(2, 1), 10, 20); c2 = atan2(1, 1); c3 = log10(1000); c4 = exp(0) + log(1);",
    "per_frame_6=c5 = 1/0; c6 = log(-1); c7 = 10^300^2; c8 = asin(2); c9 = (1 < 2) && (2 < 1) || 1;",
    "per_frame_7=r1 = rand(10); r2 = rand(10); d1 = 5; d1 *= 3; d1 -= 1; d1 /= 2; d2 = -(-3);",
  ),

  /** A warp shader that reads the last picture, a blurred copy and q values. */
  warpShader: lf(
    ...V2,
    "fDecay=1.0",
    "per_frame_1=q1 = 0.5 + 0.5*sin(time*0.3);",
    "warp_1=`shader_body",
    "warp_2=`{",
    "warp_3=`    float2 d = texsize.zw * 2;",
    "warp_4=`    float3 here = tex2D(sampler_main, uv).xyz;",
    "warp_5=`    float3 side = GetPixel(uv + float2(d.x, 0)) - GetPixel(uv - float2(d.x, 0));",
    "warp_6=`    float3 soft = GetBlur1(uv);",
    "warp_7=`    ret = lerp(here, soft, 0.2) + side.yzx * 0.1 * q1;",
    "warp_8=`    ret = saturate(ret * 0.98 - 0.004 + frac(time) * 0.0);",
    "warp_9=`}",
  ),

  /** A composite shader with matrices, a function of its own, a loop, constants and the hue of the corners. */
  compShader: lf(
    ...V2,
    "comp_1=`static const float turns = 3;",
    "comp_2=`float3 tint(float3 c, float k) { return c * (0.5 + 0.5 * k); }",
    "comp_3=`shader_body",
    "comp_4=`{",
    "comp_5=`    float2 p = uv - 0.5;",
    "comp_6=`    float2x2 m = float2x2(cos(time), -sin(time), sin(time), cos(time));",
    "comp_7=`    p = mul(p, m);",
    "comp_8=`    float3 c = 0;",
    "comp_9=`    for (int i = 0; i < 4; i++) { c += GetPixel(p * (1 + i * 0.1) + 0.5) * 0.25; }",
    "comp_10=`    c += GetBlur2(uv) * 0.3 + GetBlur3(uv) * 0.2;",
    "comp_11=`    ret = tint(c, sin(ang * turns + rad)) * hue_shader;",
    "comp_12=`}",
  ),

  /** Noise textures of all kinds, and their sizes. */
  noise: lf(
    ...V2,
    "warp_1=`shader_body {",
    "warp_2=`    float4 a = tex2D(sampler_noise_lq, uv * texsize.xy * texsize_noise_lq.zw);",
    "warp_3=`    float4 b = tex2D(sampler_noise_hq, uv + time * 0.01);",
    "warp_4=`    float4 c = tex3D(sampler_noisevol_hq, float3(uv, time * 0.1));",
    "warp_5=`    ret = tex2D(sampler_main, uv).xyz * 0.95 + (a.xyz + b.yzx + c.zxy - 1.5) * 0.01;",
    "warp_6=`}",
  ),

  /** A picture that isn't in the file: the cover stands in for it. */
  pictures: lf(
    ...V2,
    "comp_1=`sampler sampler_clouds;",
    "comp_2=`shader_body {",
    "comp_3=`    float3 sky = tex2D(sampler_clouds, uv + float2(time * 0.02, 0)).xyz;",
    "comp_4=`    ret = lerp(GetPixel(uv), sky, 0.4);",
    "comp_5=`}",
  ),

  /** What hand-edited files look like: no section, spaces around `=`, a mark in front, a key twice, gaps in the numbers. */
  gaps: `\ufeffzoom = 1.05\nZOOM=2\n  fDecay = 0.9\nper_frame_1=a = 1;\nper_frame_2=b = 2;\nper_frame_4=c = 3;\nper_pixel_0=d = 4;\n`,

  /** Equations that try to stop the page: they must end within the budget, and leave numbers. */
  hostile: lf(
    "[preset00]",
    "per_frame_1=while(1);",
    "per_frame_2=loop(100000000, x = x + 1);",
    "per_frame_3=big = 10^300 * 10^300; nan = 0/0 + log(-1) + acos(5); q1 = big + nan;",
    "per_frame_4=megabuf(1e12) = 5; megabuf(-1) = 5; q2 = megabuf(1e12) + megabuf(-1);",
    "per_pixel_1=while(1); zoom = 1.01;",
    "wavecode_0_enabled=1",
    `wave_0_per_frame1=deep = ${"(".repeat(400)}1${")".repeat(400)};`,
  ),

  /** A typo in the equations and a shader that can't be read: the rest still runs. */
  broken: lf(
    ...V2,
    "per_frame_1=zoom = 1.01;",
    "per_frame_2=rot = (0.02 * ;",
    "warp_1=`shader_body {",
    "warp_2=`    ret = tex2D(sampler_main, uv).xyz * ;",
    "warp_3=`}",
  ),

  /** How bright each blurred copy may be. */
  blur: lf(
    ...V2,
    "b1n=0.1",
    "b1x=0.8",
    "b2n=0.2",
    "b2x=0.6",
    "b3n=0.25",
    "b3x=0.5",
    "b1ed=0.4",
    "comp_1=`shader_body { ret = GetBlur1(uv) * 0.5 + GetBlur2(uv) * 0.3 + GetBlur3(uv) * 0.2 + GetPixel(uv) * 0.2; }",
  ),

  /** Rotations, chance and slowly roaming numbers in a shader. */
  rotations: lf(
    ...V2,
    "warp_1=`shader_body {",
    "warp_2=`    float3 p = mul(float3(uv - 0.5, 0.2), (float3x3)rot_s1);",
    "warp_3=`    float3 q = mul(float3(uv - 0.5, 0.1), (float3x3)rot_rand2);",
    "warp_4=`    float2 at = p.xy / (1 + p.z) + 0.5 + rand_frame.xy * 0.001;",
    "warp_5=`    ret = tex2D(sampler_main, at).xyz * 0.97 + (roam_cos.xyz + slow_roam_sin.xyz + q) * 0.003 + rand_preset.x * 0.0;",
    "warp_6=`}",
  ),

  /** An old file: version 1 names and per_vertex instead of per_pixel. */
  version1: crlf(
    "[preset00]",
    "fDecay=0.98",
    "bMotionVectorsOn=1",
    "nMotionVectorsX=8",
    "nMotionVectorsY=6",
    "fWarpAnimSpeed=2",
    "fWarpScale=0.5",
    "bTexWrap=0",
    "per_vertex_1=zoom = 0.99 + rad*0.02;",
    "per_frame_1=warp = 1.5;",
  ),

  /** The echo of the screen: zoom, strength and each orientation. */
  echo: lf(
    "[preset00]",
    "fVideoEchoZoom=1.3",
    "fVideoEchoAlpha=0.5",
    "nVideoEchoOrientation=3",
    "nWaveMode=6",
    "bWaveDots=1",
    "per_frame_1=echo_orient = int(time) % 4; echo_zoom = 1 + 0.2*sin(time);",
  ),

  /** All basic wave modes, one after the other, with the alpha going with the volume. */
  waveModes: lf(
    "[preset00]",
    "bModWaveAlphaByVolume=1",
    "fModWaveAlphaStart=0.5",
    "fModWaveAlphaEnd=1.5",
    "fWaveScale=0.8",
    "per_frame_1=wave_mode = int(time*2) % 9; wave_mystery = sin(time); wave_x = 0.5 + 0.1*sin(time); wave_y = 0.5;",
  ),

  /** Bass, middle and treble, and what an equation makes of them. */
  levels: lf(
    "[preset00]",
    "per_frame_1=q1 = bass; q2 = mid; q3 = treb; q4 = bass_att; q5 = mid_att; q6 = treb_att;",
    "per_frame_2=q7 = time; q8 = frame; q9 = fps; q10 = progress; q11 = meshx; q12 = aspectx;",
    "per_frame_3=zoom = 1 + 0.02*(bass - 1); wave_a = min(1, 0.3*treb);",
  ),
} satisfies Record<string, string>;
