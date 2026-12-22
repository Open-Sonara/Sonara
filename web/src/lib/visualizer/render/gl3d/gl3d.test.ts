import { describe, expect, it } from "vitest";
import { CAMERA_PARAMS } from "../../scene/common";
import { PaletteState } from "../../scene/palette";
import { ParamReader } from "../../scene/params";
import type { ParamValues } from "../../scene/schema";
import { CameraRig, curveAt } from "./camera";
import { History, HISTORY_BANDS } from "./history";
import { compose, hash2, identity, lookAt, mat4, multiply, perspective, project, vec3 } from "./math";
import { box, extrude, grid, polygon, segmentsFor, sphere, torus, type MeshData } from "./mesh";

const close = (a: number, b: number, digits = 4) => expect(a).toBeCloseTo(b, digits);

describe("matrices", () => {
  it("multiply by the identity changes nothing, and compose moves, turns and scales", () => {
    const m = compose(mat4(), 1, 2, 3, 0.3, -0.2, 0.1, 2);
    const out = multiply(mat4(), identity(mat4()), m);
    expect([...out]).toEqual([...m]);
    const p = new Float32Array(3);
    // The origin of the object lands where it was put.
    project(p, compose(mat4(), 1, 2, 3, 0.4, 0.2, 0.1, 5), 0, 0, 0);
    expect([...p].map((v) => Math.round(v * 1e4) / 1e4)).toEqual([1, 2, 3]);
    // Positive yaw turns −z toward +x.
    project(p, compose(mat4(), 0, 0, 0, Math.PI / 2, 0, 0, 1), 0, 0, -1);
    close(p[0], 1);
    close(p[2], 0);
  });

  it("a point straight ahead lands in the middle, one at the edge of the field of view at the edge", () => {
    const view = lookAt(mat4(), vec3(0, 0, 5), vec3(0, 0, 0), vec3(0, 1, 0));
    const both = multiply(mat4(), perspective(mat4(), 90, 2, 0.1, 100), view);
    const p = new Float32Array(3);
    const w = project(p, both, 0, 0, 0);
    close(w, 5);
    close(p[0], 0);
    close(p[1], 0);
    // 90° vertical: at distance 5 the top edge is 5 up; with aspect 2 the side edge is 10 across.
    project(p, both, 10, 5, 0);
    close(p[0], 1);
    close(p[1], 1);
  });

  it("hash2 is the engine's GLSL hash: 0–1, the same every time", () => {
    for (let i = 0; i < 50; i += 1) {
      const h = hash2(i * 3.7, i * 1.3 + 2000);
      expect(h).toBeGreaterThanOrEqual(0);
      expect(h).toBeLessThan(1);
      expect(hash2(i * 3.7, i * 1.3 + 2000)).toBe(h);
    }
  });
});

/** Every triangle faces away from the middle (closed shapes around the origin). */
function facesOut(mesh: MeshData): boolean {
  const { positions: p, indices } = mesh;
  for (let t = 0; t < indices.length; t += 3) {
    const [a, b, c] = [indices[t] * 3, indices[t + 1] * 3, indices[t + 2] * 3];
    const ux = p[b] - p[a], uy = p[b + 1] - p[a + 1], uz = p[b + 2] - p[a + 2];
    const vx = p[c] - p[a], vy = p[c + 1] - p[a + 1], vz = p[c + 2] - p[a + 2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const area = Math.hypot(nx, ny, nz);
    if (area < 1e-9) continue;
    const mx = (p[a] + p[b] + p[c]) / 3, my = (p[a + 1] + p[b + 1] + p[c + 1]) / 3, mz = (p[a + 2] + p[b + 2] + p[c + 2]) / 3;
    if (nx * mx + ny * my + nz * mz <= 0) return false;
  }
  return true;
}

describe("meshes", () => {
  it("are counter-clockwise from outside, with unit normals and indices in range", () => {
    const shapes: [string, MeshData][] = [
      ["box", box(1, 2, 3)],
      ["sphere", sphere(1, 16, 10)],
      ["prism", extrude(polygon(6, 1), 1)],
      ["star", extrude(polygon(5, 1, 0.45), 0.3)],
    ];
    for (const [name, mesh] of shapes) {
      expect(facesOut(mesh), name).toBe(true);
      const count = mesh.positions.length / 3;
      expect(mesh.normals.length).toBe(count * 3);
      expect(mesh.uvs.length).toBe(count * 2);
      for (let i = 0; i < count; i += 1) close(Math.hypot(mesh.normals[i * 3], mesh.normals[i * 3 + 1], mesh.normals[i * 3 + 2]), 1, 3);
      expect(Math.max(...mesh.indices)).toBeLessThan(count);
    }
  });

  it("a ring's triangles face away from its tube, a grid's face up", () => {
    const ring = torus(1, 0.3, 24, 12);
    const { positions: p, indices } = ring;
    for (let t = 0; t < indices.length; t += 3) {
      const [a, b, c] = [indices[t] * 3, indices[t + 1] * 3, indices[t + 2] * 3];
      const ux = p[b] - p[a], uy = p[b + 1] - p[a + 1], uz = p[b + 2] - p[a + 2];
      const vx = p[c] - p[a], vy = p[c + 1] - p[a + 1], vz = p[c + 2] - p[a + 2];
      const n = [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx];
      expect(n[0] * ring.normals[a] + n[1] * ring.normals[a + 1] + n[2] * ring.normals[a + 2]).toBeGreaterThan(0);
    }
    const flat = grid(4, 4, 3, 3);
    for (let t = 0; t < flat.indices.length; t += 3) {
      const [a, b, c] = [flat.indices[t] * 3, flat.indices[t + 1] * 3, flat.indices[t + 2] * 3];
      const ux = flat.positions[b] - flat.positions[a], uz = flat.positions[b + 2] - flat.positions[a + 2];
      const vx = flat.positions[c] - flat.positions[a], vz = flat.positions[c + 2] - flat.positions[a + 2];
      expect(uz * vx - ux * vz).toBeGreaterThan(0);
    }
  });

  it("detail gives more pieces, never fewer than 3, and survives nonsense", () => {
    expect(segmentsFor(0, 8, 64)).toBe(8);
    expect(segmentsFor(1, 8, 64)).toBe(64);
    expect(segmentsFor(Number.NaN, 8, 64)).toBe(36);
    expect(segmentsFor(-4, 1, 2)).toBe(3);
  });
});

const camera = (values: ParamValues) => new ParamReader(CAMERA_PARAMS, values, new PaletteState());
const pointer = { x: 0, y: 0, pressed: false, active: false };

function run(rig: CameraRig, reader: ParamReader<typeof CAMERA_PARAMS>, seconds: number, motion = 1, aspect = 16 / 9, start = 0): number {
  const dt = 1 / 60;
  let time = start;
  for (let i = 0; i < Math.round(seconds * 60); i += 1) {
    time += dt;
    rig.step({ camera: reader, dt, time, motion, pointer, size: { aspect } });
  }
  return time;
}

describe("camera", () => {
  it("flies at its speed, much slower with reduced motion, and never jumps", () => {
    const fast = new CameraRig();
    const reader = camera({ mode: "fly", speed: 1 });
    run(fast, reader, 4);
    const before = fast.travel;
    let last = fast.eye[2];
    let biggest = 0;
    for (let i = 0; i < 60; i += 1) {
      run(fast, reader, 1 / 60, 1, 16 / 9, 4 + i / 60);
      biggest = Math.max(biggest, Math.abs(fast.eye[2] - last));
      last = fast.eye[2];
    }
    close(fast.travel - before, 7, 1);
    expect(biggest).toBeLessThan(0.3);

    const calm = new CameraRig();
    run(calm, reader, 5, 0.15);
    expect(calm.travel).toBeLessThan(fast.travel * 0.05);
  });

  it("shakes only with full motion, and the shake stays small", () => {
    const eyes = (motion: number) => {
      const rig = new CameraRig();
      const reader = camera({ mode: "still", shake: 1, sway: 0 });
      const seen: number[] = [];
      for (let i = 0; i < 120; i += 1) {
        run(rig, reader, 1 / 60, motion, 16 / 9, 3 + i / 60);
        seen.push(rig.view[12], rig.view[13]);
      }
      return Math.max(...seen) - Math.min(...seen);
    };
    expect(eyes(1)).toBeGreaterThan(0);
    expect(eyes(1)).toBeLessThan(0.5);
    expect(eyes(0.15)).toBeLessThan(1e-6);
  });

  it("fades from one way of moving to another instead of cutting", () => {
    const rig = new CameraRig();
    const reader = camera({ mode: "orbit", speed: 1, ease: 0.5 });
    run(rig, reader, 3);
    reader.edit("mode", "fly");
    let last = [...rig.eye];
    let biggest = 0;
    for (let i = 0; i < 180; i += 1) {
      run(rig, reader, 1 / 60, 1, 16 / 9, 3 + i / 60);
      biggest = Math.max(biggest, Math.hypot(rig.eye[0] - last[0], rig.eye[1] - last[1], rig.eye[2] - last[2]));
      last = [...rig.eye];
    }
    expect(biggest).toBeLessThan(0.5);
  });

  it("a plane at z = 0 without turns is exactly as large as in 2D, on wide and tall pictures", () => {
    for (const aspect of [16 / 9, 9 / 16]) {
      const rig = new CameraRig();
      run(rig, camera({ mode: "still", sway: 0 }), 1, 1, aspect);
      const m = rig.plane(mat4(), { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 });
      const p = new Float32Array(3);
      project(p, m, aspect, 1, 0);
      close(p[0], 1, 3);
      close(p[1], 1, 3);
      project(p, m, -0.5 * aspect, -0.25, 0);
      close(p[0], -0.5, 3);
      close(p[1], -0.25, 3);
    }
  });

  it("steps back on a tall picture when it looks at the middle, so what stands there fits across", () => {
    const across = (aspect: number, x: number) => {
      const rig = new CameraRig();
      run(rig, camera({ mode: "orbit", speed: 0, sway: 0, fov: 50, distance: 1.05 }), 1, 1, aspect);
      const m = rig.viewProjection;
      return (m[0] * x + m[12]) / (m[3] * x + m[15]);
    };
    // A point 62 % of the way to the side of a wide picture (Orrery's ring) stays inside a tall one.
    const x = 0.62 / across(16 / 9, 1);
    close(across(16 / 9, x), 0.62, 3);
    expect(Math.abs(across(9 / 16, x))).toBeLessThan(0.9);
    // Flying is not framed on the middle: it keeps its place.
    const fly = (aspect: number) => {
      const rig = new CameraRig();
      run(rig, camera({ mode: "fly", speed: 0 }), 1, 1, aspect);
      return rig.eye[2];
    };
    close(fly(9 / 16), fly(16 / 9), 6);
  });

  it("turns a plane as the lyrics' own plane does", () => {
    const rig = new CameraRig();
    run(rig, camera({ mode: "still", sway: 0 }), 1);
    const p = new Float32Array(3);
    const at = { x: 0, y: 0, z: 0, yaw: 0, pitch: 30, roll: 0, scale: 1 };
    // Pitch: its top comes toward the viewer.
    let m = rig.plane(mat4(), at);
    expect(project(p, m, 0, 1, 0)).toBeLessThan(project(p, m, 0, -1, 0));
    // Yaw: its right side goes away.
    m = rig.plane(mat4(), { ...at, pitch: 0, yaw: 30 });
    expect(project(p, m, 1, 0, 0)).toBeGreaterThan(project(p, m, -1, 0, 0));
    // Roll: turned against the clock, its right side goes up.
    m = rig.plane(mat4(), { ...at, pitch: 0, roll: 30 });
    project(p, m, 1, 0, 0);
    expect(p[1]).toBeGreaterThan(0.1);
  });

  it("sees as much across on a tall picture as up on a wide one", () => {
    const wide = new CameraRig();
    const tall = new CameraRig();
    run(wide, camera({ fov: 60 }), 1, 1, 16 / 9);
    run(tall, camera({ fov: 60 }), 1, 1, 9 / 16);
    expect(wide.fov).toBe(60);
    close(Math.atan(Math.tan((tall.fov * Math.PI) / 360) * (9 / 16)), Math.PI / 6, 3);
  });

  it("follows a smooth curve", () => {
    const a = new Float32Array(3);
    const b = new Float32Array(3);
    for (let s = 0; s < 400; s += 7.3) {
      curveAt(a, s);
      curveAt(b, s + 0.01);
      expect(Math.hypot(b[0] - a[0], b[1] - a[1])).toBeLessThan(0.01);
      close(b[2] - a[2], -0.01, 4);
    }
  });
});

describe("history", () => {
  it("writes each new row once, from the music, and flat without analysis", () => {
    const history = new History();
    const silent = { bands: new Float32Array(32), hasSpectrum: false, basis: "none" } as never;
    history.advance(10, silent, 1 / 60);
    for (let i = 0; i < HISTORY_BANDS; i += 1) expect(history.at(i / (HISTORY_BANDS - 1), 10)).toBe(0);
    const loud = { bands: new Float32Array(32).fill(0.8), hasSpectrum: true, basis: "live" } as never;
    for (let i = 0; i < 120; i += 1) history.advance(10 + Math.floor(i / 10), loud, 1 / 60);
    expect(history.at(0.5, 21)).toBeGreaterThan(0.5);
    // A row once written stays as it was.
    const kept = history.at(0.5, 15);
    for (let i = 0; i < 30; i += 1) history.advance(21, silent, 1 / 60);
    expect(history.at(0.5, 15)).toBe(kept);
  });
});
