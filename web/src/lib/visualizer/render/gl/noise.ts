/**
 * Blue noise: grain without lumps, 64 × 64, made here once (a few milliseconds). White noise from which a blurred copy
 * of itself is taken away again and again, then ranked so that every value appears equally often.
 */
export const NOISE_SIZE = 64;

export function blueNoise(size = NOISE_SIZE, rounds = 6): Uint8Array {
  const count = size * size;
  let values = new Float32Array(count);
  let x = 0x2545f491;
  for (let i = 0; i < count; i += 1) {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    values[i] = (x >>> 0) / 4294967296;
  }
  const kernel = [0.06, 0.24, 0.4, 0.24, 0.06];
  const blurred = new Float32Array(count);
  const half = new Float32Array(count);
  const order = Array.from({ length: count }, (_, i) => i);
  for (let round = 0; round < rounds; round += 1) {
    for (let i = 0; i < count; i += 1) {
      const row = Math.floor(i / size) * size;
      let sum = 0;
      for (let k = -2; k <= 2; k += 1) sum += kernel[k + 2] * values[row + ((i - row + k + size) % size)];
      half[i] = sum;
    }
    for (let i = 0; i < count; i += 1) {
      let sum = 0;
      for (let k = -2; k <= 2; k += 1) sum += kernel[k + 2] * half[(i + k * size + count) % count];
      blurred[i] = values[i] - sum;
    }
    order.sort((a, b) => blurred[a] - blurred[b]);
    const next = new Float32Array(count);
    for (let rank = 0; rank < count; rank += 1) next[order[rank]] = (rank + 0.5) / count;
    values = next;
  }
  const out = new Uint8Array(count);
  for (let i = 0; i < count; i += 1) out[i] = Math.floor(values[i] * 256);
  return out;
}
