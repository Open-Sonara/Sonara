/** What a new shader layer draws: short enough to read, and every line shows something that can be used. */
export const STARTER = `// Rings that follow the bass. u_p1: how many, u_p2: how soft.
vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  float r = length(p);
  float angle = atan(p.y, p.x) / TAU + 0.5;

  float level = spectrum(abs(angle * 2.0 - 1.0));
  float rings = 0.5 + 0.5 * cos(r * mix(8.0, 60.0, u_p1) - uPhase * 2.0 - uBass * 3.0);
  float light = pow(rings, mix(12.0, 1.5, u_p2)) * (1.0 - smoothstep(0.1, 1.4, r));
  light *= 0.35 + 0.65 * level;

  vec3 color = palette(r * 0.6 + angle * 0.2) * light;
  return vec4(color + grain() / 255.0, clamp(light, 0.0, 1.0));
}
`;
