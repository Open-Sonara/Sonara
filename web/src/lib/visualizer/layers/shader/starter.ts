/** What a new shader layer draws: short enough to read, and every line shows something that can be used. */
export const STARTER = `// Rings that follow the bass. The two values appear as controls.
uniform float rings;    // "How many rings" 8..60 = 34
uniform float softness; // "Softness" 0..1 = 0.5

vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  float r = length(p);
  float angle = atan(p.y, p.x) / TAU + 0.5;

  float level = spectrum(abs(angle * 2.0 - 1.0));
  float ring = 0.5 + 0.5 * cos(r * rings - uPhase * 2.0 - uBass * 3.0);
  float light = pow(ring, mix(12.0, 1.5, softness)) * (1.0 - smoothstep(0.1, 1.4, r));
  light *= 0.35 + 0.65 * level;

  vec3 color = palette(r * 0.6 + angle * 0.2) * light;
  return vec4(color + grain() / 255.0, clamp(light, 0.0, 1.0));
}
`;
