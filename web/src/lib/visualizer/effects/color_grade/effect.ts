import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

const gray = (level: number, alpha: number) => `rgba(${level},${level},${level},${alpha})`;

export const { create } = passEffect<typeof PARAMS>({
  fragment: `
/** Tints without covering: what is black stays black. */
vec3 soft(vec3 b, vec3 s) { return mix(b - (1.0 - 2.0 * s) * b * (1.0 - b), b + (2.0 * s - 1.0) * (sqrt(max(b, 0.0)) - b), step(0.5, s)); }
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  if (s.a <= 0.0) return s;
  vec3 c = s.rgb / s.a * u_brightness;
  c *= 1.0 + u_warmth * vec3(0.16, 0.02, -0.2);
  c = max((c - 0.4) * u_contrast + 0.4, 0.0);
  c = max(mix(vec3(luma(c)), c, u_saturation), 0.0);
  c = mix(c, soft(min(c, 1.0), u_tone.rgb) + max(c - 1.0, 0.0), u_tone_amount * u_tone.a);
  c = mix(c, c * 0.8 + 0.14, u_fade);
  return vec4(c * s.a, s.a);
}`,
  flat(to, source, { width, height }, { params }) {
    const fill = (operation: GlobalCompositeOperation, color: string) => {
      to.globalCompositeOperation = operation;
      to.fillStyle = color;
      to.fillRect(0, 0, width, height);
    };
    const [brightness, contrast, saturation, warmth] = [params.num("brightness"), params.num("contrast"), params.num("saturation"), params.num("warmth")];
    to.drawImage(source, 0, 0);
    if (brightness > 1) {
      to.globalCompositeOperation = "lighter";
      to.globalAlpha = Math.min(1, brightness - 1);
      to.drawImage(source, 0, 0);
      to.globalAlpha = 1;
    } else if (brightness < 1) fill("source-atop", gray(0, 1 - brightness));
    if (warmth !== 0) fill("soft-light", warmth > 0 ? `rgba(255,150,40,${warmth * 0.35})` : `rgba(50,130,255,${-warmth * 0.35})`);
    if (contrast < 1) fill("source-atop", gray(102, 1 - contrast));
    else if (contrast > 1) {
      to.globalCompositeOperation = "soft-light";
      to.globalAlpha = Math.min(1, contrast - 1);
      to.drawImage(source, 0, 0);
      to.globalAlpha = 1;
    }
    if (saturation < 1) fill("saturation", gray(128, 1 - saturation));
    else if (saturation > 1) fill("saturation", `hsla(0,100%,50%,${(saturation - 1) * 0.35})`);
    const tone = params.num("tone_amount");
    if (tone > 0) {
      to.globalAlpha = tone;
      fill("soft-light", params.css("tone"));
      to.globalAlpha = 1;
    }
    const fade = params.num("fade");
    if (fade > 0) fill("source-atop", gray(178, fade * 0.2));
    // Blending also paints where the picture is transparent.
    to.globalCompositeOperation = "destination-in";
    to.drawImage(source, 0, 0);
  },
});
