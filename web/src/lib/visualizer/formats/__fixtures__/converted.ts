/**
 * Presets in the form of the packs converted for Butterchurn (JSON), written for Sonara's tests. All of them are
 * original. The JavaScript in them is read as text and never run.
 */
const json = (preset: object): string => JSON.stringify(preset);

export const CONVERTED = {
  /** MilkDrop's own equations next to the JavaScript: those count. */
  eel: json({
    version: 2,
    baseVals: { decay: 0.94, gammaadj: 1.4, wave_mode: 3, additivewave: 1, wave_r: 0.3, wave_g: 0.9, wave_b: 0.6, zoom: 1.01, mv_a: 0 },
    init_eqs_eel: "q1 = 0.75; // a comment",
    init_eqs_str: "a.q1 = 99;",
    frame_eqs_eel: "zoom = 1 + 0.02*sin(time*q1);\nrot = 0.01*bass_att;",
    frame_eqs_str: "a.zoom = 5;",
    pixel_eqs_eel: "",
    pixel_eqs_str: "",
    warp: "",
    comp: "",
    shapes: [],
    waves: [],
  }),

  /** Only JavaScript, as the converter writes it. */
  script: json({
    version: 2,
    baseVals: { decay: 0.97, wave_mode: 1, wave_a: 0.6, warp: 0.3 },
    init_eqs_str: "a.spin=0;a.count=0;a.q2=0;",
    frame_eqs_str:
      "a.spin+=div(.5,a.fps)*a.bass;a.rot=.01*Math.sin(a.spin);a.count=mod(a.count+1,60);a.q2=above(a.count,30)?1:0;" +
      "a.wave_r=.5+.5*Math.cos(a.time);a.wave_g=sqr(Math.sin(.5*a.time));a.wave_b=bnot(a.q2);" +
      "for(var i=a.k=0;8>i;i++)a.gmegabuf[Math.floor(a.k)]=a.k*2,a.k+=1;a.q3=a.gmegabuf[Math.floor(3)];",
    pixel_eqs_str: "a.zoom=1+.02*a.rad*a.q2;a.dx=.001*Math.sin(10*a.y+a.time);",
    warp: "",
    comp: "",
    shapes: [],
    waves: [],
  }),

  /** Shaders in GLSL, as the converted packs have them. */
  glsl: json({
    version: 2,
    baseVals: { decay: 1, wave_a: 0.4 },
    frame_eqs_str: "a.q1=.5+.5*Math.sin(.4*a.time);",
    warp:
      " shader_body { \n  vec2 d_1;\n  d_1 = (texsize.zw * 2.0);\n  vec3 c_2;\n  c_2 = (texture (sampler_main, uv).xyz * 0.97);\n" +
      "  c_2 = (c_2 + ((texture (sampler_blur1, uv).xyz * scale1) + bias1) * 0.02);\n  c_2.x = (c_2.x + (texture (sampler_main, (uv + vec2(d_1.x, 0.0))).y * 0.01));\n" +
      "  vec4 tmpvar_3;\n  tmpvar_3.w = 1.0;\n  tmpvar_3.xyz = (c_2 - 0.003);\n  ret = tmpvar_3.xyz;\n }",
    comp:
      " shader_body { \n  vec2 p_1;\n  p_1 = (uv - 0.5);\n  mat2 m_2;\n  m_2[0] = vec2(cos(q1), sin(q1));\n  m_2[1] = vec2(-sin(q1), cos(q1));\n" +
      "  p_1 = (m_2 * p_1);\n  vec3 c_3;\n  c_3 = texture (sampler_main, (p_1 + 0.5)).xyz;\n  c_3 = (c_3 * (1.0 + (0.3 * hue_shader)));\n" +
      "  ret = clamp (c_3, 0.0, 1.0);\n }",
    shapes: [],
    waves: [],
  }),

  /** Waves and shapes with equations of their own. */
  parts: json({
    version: 2,
    baseVals: { decay: 0.9, wave_a: 0 },
    shapes: [
      {
        baseVals: { enabled: 1, sides: 5, num_inst: 3, rad: 0.1, additive: 1, r: 0.2, g: 0.6, b: 1, a: 0.7, a2: 0.1, border_a: 0.5, thickoutline: 1 },
        init_eqs_str: "a.t1=.3;",
        frame_eqs_str: "a.x=.5+a.t1*Math.cos(2.0944*a.instance+a.time);a.y=.5+a.t1*Math.sin(2.0944*a.instance+a.time);a.ang=a.time;",
      },
      { baseVals: { enabled: 0 } },
    ],
    waves: [
      {
        baseVals: { enabled: 1, samples: 128, thick: 1, additive: 1, r: 1, g: 0.4, b: 0.1, a: 0.8 },
        init_eqs_str: "a.t2=0;",
        frame_eqs_str: "a.t2=a.t2+.01;",
        point_eqs_str: "a.x=a.sample;a.y=.5+.25*a.value1+.05*Math.sin(a.t2+6.28*a.sample);a.g=a.sample;",
      },
    ],
  }),

  /** Something the converter wrote that isn't a number: that part is left out, the rest runs. */
  unusual: json({
    version: 2,
    baseVals: { decay: 0.95, zoom: 1.02 },
    frame_eqs_str: "a.rot=.01;a.names=['left','right'];",
    pixel_eqs_str: "a.zoom=1.01;",
    warp: " shader_body { \n  ret = texture (sampler_main, uv).xyz * missing_value;\n }",
    comp: "",
  }),
} satisfies Record<string, string>;
