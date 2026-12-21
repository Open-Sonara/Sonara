/** Response curves of mappings, graph nodes and timelines: 0–1 in, 0–1 out. */
export const CURVES = [
  { id: "linear", label: "Linear" },
  { id: "ease", label: "Soft start and end" },
  { id: "square", label: "Quiet stays quiet" },
  { id: "sqrt", label: "Quiet counts more" },
  { id: "exp", label: "Only the loudest" },
  { id: "smoothstep", label: "Soft switch" },
  { id: "step", label: "On or off" },
] as const;

export type CurveId = (typeof CURVES)[number]["id"];

const E3 = Math.exp(3) - 1;

export function curve(id: string, x: number): number {
  switch (id) {
    case "ease":
      return 0.5 - 0.5 * Math.cos(Math.PI * x);
    case "square":
      return x * x;
    case "sqrt":
      return Math.sqrt(x);
    case "exp":
      return (Math.exp(3 * x) - 1) / E3;
    case "smoothstep": {
      const t = Math.max(0, Math.min(1, (x - 0.25) / 0.5));
      return t * t * (3 - 2 * t);
    }
    case "step":
      return x >= 0.5 ? 1 : 0;
    default:
      return x;
  }
}
