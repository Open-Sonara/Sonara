/**
 * The camera of a scene with 3D layers: one per running scene, moved once per frame from `scene.camera`, given to every
 * layer as `ctx.space`. Pure maths: Canvas 2D versions project with the same matrices as WebGL.
 *
 * World: y up, the stage's middle at the origin, the camera 6 units away (× `distance`) at 3 × `height`. Flying goes
 * along −z, `curve` along `curveAt`. Every value glides over `ease` seconds; a new mode crossfades from the old pose.
 * Reduced motion multiplies every movement by `ctx.motion` and turns the shake off.
 */
import type { CAMERA_PARAMS } from "../../scene/common";
import type { ParamReader } from "../../scene/params";
import type { PlaneAt, Pointer, Space } from "../types";
import { approach, compose, drift, lookAt, mat4, multiply, perspective, set3, vec3 } from "./math";

/** World units from the stage's middle at `distance` 1. */
export const UNIT_DISTANCE = 6;
/** World units per second at `speed` 1 when flying. */
export const FLY_SPEED = 7;
export const NEAR = 0.05;
export const FAR = 320;

const RAD = Math.PI / 180;
const CROSSFADE_S = 1.6;

/** The path of `curve` (and of tunnels): a gentle bend left and right, up and down, along −z. */
export const CURVE = { ax: 3.2, kx: 0.041, bx: 1.5, lx: 0.093, ay: 1.1, ky: 0.067 } as const;

export function curveAt(out: Float32Array, s: number): Float32Array {
  const { ax, kx, bx, lx, ay, ky } = CURVE;
  return set3(out, ax * Math.sin(s * kx) + bx * Math.sin(s * lx + 1.3), ay * Math.sin(s * ky + 0.7), -s);
}

/** The same in GLSL, for vertex shaders that build along the path. */
export const CURVE_GLSL = `vec3 curveAt(float s) {
  return vec3(${CURVE.ax.toFixed(4)} * sin(s * ${CURVE.kx.toFixed(4)}) + ${CURVE.bx.toFixed(4)} * sin(s * ${CURVE.lx.toFixed(4)} + 1.3), ${CURVE.ay.toFixed(4)} * sin(s * ${CURVE.ky.toFixed(4)} + 0.7), -s);
}
`;

type Mode = "still" | "sway" | "orbit" | "fly" | "curve" | "dolly";
const MODES: readonly string[] = ["still", "sway", "orbit", "fly", "curve", "dolly"];

export interface RigInput {
  camera: ParamReader<typeof CAMERA_PARAMS>;
  dt: number;
  time: number;
  motion: number;
  pointer: Pointer;
  size: { aspect: number };
}

/** Values that glide. */
interface Smooth {
  fov: number;
  distance: number;
  height: number;
  turn: number;
  tilt: number;
  sway: number;
  shake: number;
  speed: number;
}

export class CameraRig implements Space {
  readonly view = mat4();
  readonly projection = mat4();
  readonly viewProjection = mat4();
  readonly eye = vec3(0, 0.6, UNIT_DISTANCE);
  readonly forward = vec3(0, 0, -1);
  fov = 60;
  travel = 0;
  /** How far the camera is turned from its pose right now (sway, shake, pointer, bank), radians: the plane follows it. */
  readonly lean = vec3();
  private aspect = 16 / 9;
  private smooth: Smooth | null = null;
  private mode: Mode = "still";
  private orbit = 0;
  private dolly = 0;
  private look = new Float32Array(2);
  /** The pose of the mode before, while the new one fades in. */
  private readonly fromEye = vec3();
  private readonly fromTarget = vec3();
  private fade = 1;
  private readonly target = vec3();
  private readonly up = vec3(0, 1, 0);
  private readonly point = vec3();
  private readonly ahead = vec3();
  private readonly plain = mat4();
  private readonly model = mat4();
  private readonly planeEye = vec3();
  private readonly origin = vec3();
  private readonly planeUp = vec3(0, 1, 0);
  private readonly planeView = mat4();
  private readonly planeLens = mat4();
  private planeAspect = 0;

  constructor(private readonly seed = 0.37) {}

  step(input: RigInput): this {
    const { camera, motion } = input;
    const dt = Math.max(0, Math.min(0.1, input.dt));
    const calm = motion < 1 ? motion : 1;
    const ease = camera.num("ease");
    const wanted: Smooth = SCRATCH;
    wanted.fov = camera.num("fov");
    wanted.distance = camera.num("distance");
    wanted.height = camera.num("height");
    wanted.turn = camera.num("turn");
    wanted.tilt = camera.num("tilt");
    wanted.sway = camera.num("sway");
    // Off with reduced motion, as the setting promises.
    wanted.shake = motion < 0.5 ? 0 : camera.num("shake");
    wanted.speed = camera.num("speed");
    const first = !this.smooth;
    const s = (this.smooth ??= { ...wanted });
    for (const key of KEYS) s[key] = approach(s[key], wanted[key], dt, ease);

    const mode = (MODES.includes(camera.str("mode")) ? camera.str("mode") : "still") as Mode;
    // A new mode crossfades from where the camera is; the first one is simply there.
    if (mode !== this.mode) {
      set3(this.fromEye, this.eye[0], this.eye[1], this.eye[2]);
      set3(this.fromTarget, this.target[0], this.target[1], this.target[2]);
      this.fade = first ? 1 : 0;
      this.mode = mode;
    }
    this.fade = Math.min(1, this.fade + dt / CROSSFADE_S);

    // Movement: never a jump, also when the speed changes.
    // Squared: with reduced motion (0.15) the camera all but stops, rather than going on at a crawl.
    const pace = s.speed * calm * calm;
    if (mode === "fly" || mode === "curve") this.travel += pace * FLY_SPEED * dt;
    if (mode === "orbit") this.orbit += pace * 0.32 * dt;
    if (mode === "dolly") this.dolly += pace * 0.45 * dt;

    // Small turns: sway in every mode but "still", shake on top, the pointer when allowed.
    const t = input.time;
    const sway = mode === "still" ? 0 : s.sway * calm;
    const shake = s.shake;
    const pointer = input.pointer;
    const lookOn = camera.bool("look") && pointer.active;
    this.look[0] = approach(this.look[0], lookOn ? pointer.x * 12 * RAD : 0, dt, 0.5);
    this.look[1] = approach(this.look[1], lookOn ? pointer.y * 8 * RAD : 0, dt, 0.5);
    const swayT = t * (0.22 + 0.25 * Math.min(2, s.speed));
    const shakeT = t * 9;
    const yaw = (drift(swayT, this.seed) * 7 * sway + drift(shakeT, this.seed + 0.5) * 1.4 * shake) * RAD + this.look[0];
    const pitch = (drift(swayT * 0.8, this.seed + 0.21) * 4 * sway + drift(shakeT * 1.1, this.seed + 0.9) * 1.1 * shake) * RAD + this.look[1];
    let roll = (drift(swayT * 0.6, this.seed + 0.63) * 2.5 * sway + drift(shakeT * 0.9, this.seed + 0.3) * 0.8 * shake) * RAD;

    const distance = s.distance * UNIT_DISTANCE;
    const height = s.height * 3;
    const turn = s.turn * RAD;
    const tilt = s.tilt * RAD;
    const { eye, target, up } = this;
    set3(up, 0, 1, 0);
    if (mode === "fly") {
      set3(eye, 0, height, -this.travel);
      set3(target, eye[0] + Math.sin(turn) * 10, eye[1], eye[2] - Math.cos(turn) * 10);
    } else if (mode === "curve") {
      curveAt(eye, this.travel);
      eye[1] += height;
      curveAt(this.ahead, this.travel + 6);
      set3(target, this.ahead[0], this.ahead[1] + height, this.ahead[2]);
      // Leaning into the bend, as a ride does.
      curveAt(this.point, this.travel + 14);
      const bend = (this.point[0] - 2 * this.ahead[0] + eye[0]) * 0.09;
      roll += Math.max(-0.35, Math.min(0.35, bend)) * (0.4 + sway) * calm;
      // Turning to look around inside it.
      const dx = target[0] - eye[0];
      const dz = target[2] - eye[2];
      const c = Math.cos(turn);
      const sn = Math.sin(turn);
      target[0] = eye[0] + dx * c - dz * sn;
      target[2] = eye[2] + dx * sn + dz * c;
    } else {
      const around = turn + this.orbit;
      // A camera that looks at the middle steps back on a tall picture, so what stands there fits across as on a wide one.
      const tall = input.size.aspect < 1 ? Math.min(1.6, 1 / Math.sqrt(Math.max(0.2, input.size.aspect))) : 1;
      const reach = tall * (mode === "dolly" ? distance * (1 - 0.32 * (0.5 - 0.5 * Math.cos(this.dolly * Math.PI))) : distance);
      set3(eye, Math.sin(around) * reach, height, Math.cos(around) * reach);
      set3(target, 0, 0, 0);
    }
    // Sway also moves the camera a little, not only its direction.
    const nudge = (0.06 * sway + 0.015 * shake) * Math.max(1, distance * 0.25);
    eye[0] += drift(swayT * 0.9 + 3, this.seed) * nudge;
    eye[1] += drift(swayT * 0.7 + 7, this.seed) * nudge * 0.6;

    if (this.fade < 1) {
      const k = this.fade * this.fade * (3 - 2 * this.fade);
      for (let i = 0; i < 3; i += 1) {
        eye[i] = this.fromEye[i] + (eye[i] - this.fromEye[i]) * k;
        target[i] = this.fromTarget[i] + (target[i] - this.fromTarget[i]) * k;
      }
    }

    lookAt(this.plain, eye, target, up);
    // Tilt, then the small turns, in the camera's own frame (after the view: they turn what it sees).
    this.lean[0] = pitch;
    this.lean[1] = yaw;
    this.lean[2] = roll;
    compose(this.model, 0, 0, 0, yaw, pitch + tilt, roll, 1);
    transposeInto(this.model);
    multiply(this.view, this.model, this.plain);
    const v = this.view;
    set3(this.forward, -v[2], -v[6], -v[10]);
    this.aspect = input.size.aspect;
    // The field of view is that of the shorter side, so a tall screen sees as much across as a wide one sees up.
    this.fov = this.aspect >= 1 ? s.fov : Math.min(130, (Math.atan(Math.tan((s.fov * Math.PI) / 360) / Math.max(0.2, this.aspect)) * 360) / Math.PI);
    perspective(this.projection, this.fov, this.aspect, NEAR, FAR);
    multiply(this.viewProjection, this.projection, this.view);
    this.planeAspect = 0;
    return this;
  }

  /** See `Space.plane`. */
  plane(out: Float32Array, at: PlaneAt): Float32Array {
    if (this.planeAspect !== this.aspect) this.planeCamera();
    compose(this.model, at.x, at.y, at.z, -at.yaw * RAD, at.pitch * RAD, at.roll * RAD, at.scale);
    return multiply(out, this.planeView, this.model);
  }

  /** The plane's own camera: as far away as makes z = 0 as large as in 2D, turned by the camera's small turns only. */
  private planeCamera(): void {
    const f = 1 / Math.tan((this.fov * Math.PI) / 360);
    const [pitch, yaw, roll] = this.lean;
    // A third of the camera's own turns: in the same space, and still readable.
    const k = 0.35;
    set3(this.planeEye, f * Math.sin(yaw * k) * Math.cos(pitch * k), f * Math.sin(-pitch * k), f * Math.cos(yaw * k) * Math.cos(pitch * k));
    set3(this.planeUp, Math.sin(roll * k), Math.cos(roll * k), 0);
    lookAt(this.planeView, this.planeEye, this.origin, this.planeUp);
    perspective(this.planeLens, this.fov, this.aspect, NEAR, FAR);
    multiply(this.planeView, this.planeLens, this.planeView);
    this.planeAspect = this.aspect;
  }
}

const KEYS: readonly (keyof Smooth)[] = ["fov", "distance", "height", "turn", "tilt", "sway", "shake", "speed"];
const SCRATCH: Smooth = { fov: 0, distance: 0, height: 0, turn: 0, tilt: 0, sway: 0, shake: 0, speed: 0 };

/** A rotation's inverse is its transpose: in place, for the upper 3×3 (no translation in it). */
function transposeInto(m: Float32Array): void {
  let t = m[1];
  m[1] = m[4];
  m[4] = t;
  t = m[2];
  m[2] = m[8];
  m[8] = t;
  t = m[6];
  m[6] = m[9];
  m[9] = t;
}
