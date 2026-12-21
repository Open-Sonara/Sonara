/**
 * The programs of the picture pipeline. In every texture here row 0 is the top of the picture (v runs down, as MilkDrop's
 * shaders expect it); only the last pass turns it for the screen.
 */
import { FRAME_BLOCK } from "../../render/gl/glsl";
import { LINE, TEXTURED } from "./geometry";

const HEAD = "#version 300 es\nprecision highp float;\n";

/** Two triangles per field of the mesh. Each vertex works out where its point was in the last picture. */
export const WARP_VERTEX = `${HEAD}
layout(location = 0) in vec2 aPlace;
layout(location = 1) in vec4 aZoom;
layout(location = 2) in vec4 aCenter;
layout(location = 3) in vec2 aStretch;
uniform vec2 uAspect;
uniform vec2 uWarp;
uniform vec4 uTurns;
out vec2 vUv;
out vec2 vPlace;
void main() {
  vec2 p = aPlace;
  float time = uWarp.x, k = uWarp.y;
  float zoom = max(aZoom.x, 1e-4), zoomexp = max(aZoom.y, 1e-4), rot = aZoom.z, warp = aZoom.w * 0.0035;
  vec2 center = aCenter.xy;
  float inverse = 1.0 / pow(zoom, pow(zoomexp, length(p * uAspect) * 2.0 - 1.0));
  vec2 uv = p * vec2(1.0, -1.0) * uAspect * 0.5 * inverse + 0.5;
  uv = (uv - center) / mix(aStretch, vec2(1.0), equal(aStretch, vec2(0.0))) + center;
  uv += warp * vec2(sin(time * 0.333 + k * (p.x * uTurns.x - p.y * uTurns.w)) + cos(time * 0.753 - k * (p.x * uTurns.y - p.y * uTurns.z)),
                    cos(time * 0.375 - k * (p.x * uTurns.z + p.y * uTurns.y)) + sin(time * 0.825 + k * (p.x * uTurns.x + p.y * uTurns.w)));
  vec2 from = uv - center;
  float c = cos(rot), s = sin(rot);
  uv = vec2(from.x * c - from.y * s, from.x * s + from.y * c) + center - aCenter.zw;
  vUv = (uv - 0.5) / uAspect + 0.5;
  vPlace = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  gl_Position = vec4(p.x, -p.y, 0.0, 1.0);
}`;

/** The last pass: v is turned, everything else stays. */
export const SCREEN_VERTEX = `${HEAD}
out vec2 vUv;
out vec2 vPlace;
void main() {
  vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
  vUv = vPlace = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5);
  gl_Position = vec4(p, 0.0, 1.0);
}`;

export const WARP = `
uniform sampler2D uTexture0;
uniform float uDecay;
in vec2 vUv;
out vec4 fragColor;
void main() { fragColor = vec4(textureLod(uTexture0, vUv, 0.0).rgb * uDecay, 1.0); }`;

/** What the person set, on top of the preset's own picture. */
export const FINISH = `${FRAME_BLOCK}
uniform sampler2D uPaletteMap;
uniform vec2 uShow;
vec3 finish(vec3 color) {
  if (uShow.y > 0.0) {
    float l = dot(color, vec3(0.2126, 0.7152, 0.0722));
    vec3 own = texture(uPaletteMap, vec2(l * (uPaletteCount - 1.0) / uPaletteCount + uPaletteTurn, 0.5)).rgb;
    // Dark places take the background, the brightest ones go towards the ink.
    own = mix(mix(uBackground.rgb, own, smoothstep(0.0, 0.3, l)), uInk.rgb, smoothstep(0.75, 1.0, l) * 0.6);
    color = mix(color, own, uShow.y);
  }
  return color * uShow.x;
}
`;

/** Echo, gamma and the four switches of presets without a shader for the last pass. */
export const COMPOSITE = `
uniform sampler2D uTexture0;
uniform vec4 uEcho;
uniform vec2 uLight;
uniform vec4 uSwitches;
uniform vec3 uHue[4];
in vec2 vPlace;
out vec4 fragColor;
void main() {
  vec3 color = textureLod(uTexture0, vPlace, 0.0).rgb;
  if (uEcho.x > 0.0) color = mix(color, textureLod(uTexture0, (vPlace - 0.5) * uEcho.zw / uEcho.y + 0.5, 0.0).rgb, uEcho.x);
  color *= uLight.x;
  color *= mix(vec3(1.0), mix(mix(uHue[0], uHue[1], vPlace.x), mix(uHue[2], uHue[3], vPlace.x), vPlace.y), uLight.y);
  color = min(color, 1.0);
  if (uSwitches.x > 0.0) color = sqrt(color);
  if (uSwitches.y > 0.0) color *= color;
  if (uSwitches.z > 0.0) color *= (1.0 - color) * 4.0;
  if (uSwitches.w > 0.0) color = 1.0 - color;
  fragColor = vec4(finish(clamp(color, 0.0, 1.0)), 1.0);
}`;

/**
 * One direction of a soft blur: 16 texels in 8 reads. The first direction also stretches the values between the
 * preset's least and most to the texture's whole range, the second one darkens the edges.
 */
export const BLUR = `
uniform sampler2D uTexture0;
uniform vec2 uStep;
uniform vec2 uRange;
uniform float uEdge;
in vec2 vUv;
out vec4 fragColor;
void main() {
  vec3 sum = vec3(0.0);
  float all = 0.0;
  for (int i = 0; i < 4; i++) {
    float a = float(i) * 2.0 + 0.5, wa = exp(-a * a / 26.0), wb = exp(-(a + 1.0) * (a + 1.0) / 26.0);
    float at = a + wb / (wa + wb);
    sum += (textureLod(uTexture0, vUv + uStep * at, 0.0).rgb + textureLod(uTexture0, vUv - uStep * at, 0.0).rgb) * (wa + wb);
    all += 2.0 * (wa + wb);
  }
  vec3 color = sum / all * uRange.x + uRange.y;
  vec2 near = min(vUv, 1.0 - vUv);
  color *= mix(1.0, sqrt(clamp(min(near.x, near.y) * 25.0, 0.0, 1.0)), uEdge);
  fragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}`;

export const GEOMETRY_VERTEX = `${HEAD}
layout(location = 0) in vec4 aPlace;
layout(location = 1) in vec4 aColor;
layout(location = 2) in float aKind;
out vec2 vUv;
out vec4 vColor;
flat out float vKind;
void main() {
  vUv = aPlace.zw;
  vColor = aColor;
  vKind = aKind;
  gl_Position = vec4(aPlace.x, -aPlace.y, 0.0, 1.0);
}`;
export const GEOMETRY = `
uniform sampler2D uTexture0;
in vec2 vUv;
in vec4 vColor;
flat in float vKind;
out vec4 fragColor;
void main() {
  fragColor = vColor;
  if (vKind == ${LINE}.0) fragColor.a *= clamp(vUv.y + 0.5 - abs(vUv.x), 0.0, 1.0);
  else if (vKind == ${TEXTURED}.0) fragColor.rgb *= textureLod(uTexture0, vUv, 0.0).rgb;
}`;

/** Between two steps of a preset that runs slower than the screen. */
export const MIX = `
uniform sampler2D uTexture0;
uniform sampler2D uTexture1;
uniform float uAmount;
in vec2 vUv;
out vec4 fragColor;
void main() { fragColor = mix(textureLod(uTexture0, vUv, 0.0), textureLod(uTexture1, vUv, 0.0), uAmount); }`;

/** The first picture: the cover (or soft noise without one), so presets that grow from what is there have something. */
export const SEED = `
uniform sampler2D uTexture0;
uniform vec3 uFit;
in vec2 vUv;
out vec4 fragColor;
void main() { fragColor = vec4(textureLod(uTexture0, (vUv - 0.5) * uFit.xy + 0.5, 0.0).rgb * uFit.z, 1.0); }`;
