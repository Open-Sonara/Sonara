import { useCallback, useRef, type Ref } from "react";

/** How far a wheel event moves, in pixels (some mice report lines or pages). */
function wheelPixels(e: WheelEvent, el: HTMLElement): number {
  if (e.deltaMode === 1) return e.deltaY * 16;
  if (e.deltaMode === 2) return e.deltaY * el.clientWidth;
  return e.deltaY;
}

/**
 * A ref that lets an ordinary (vertical) mouse wheel scroll a row that only scrolls sideways: filter chips, tab strips.
 * It does nothing when the row fits, at either end (the page scrolls on), for sideways trackpad swipes (the browser
 * handles those) and for pinch zoom.
 */
export function useWheelScrollX<T extends HTMLElement>(): (el: T | null) => void {
  const detach = useRef<(() => void) | null>(null);
  return useCallback((el: T | null) => {
    detach.current?.();
    detach.current = null;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
      const max = el.scrollWidth - el.clientWidth;
      if (max <= 0) return;
      const next = Math.max(0, Math.min(max, el.scrollLeft + wheelPixels(e, el)));
      if (next === el.scrollLeft) return;
      e.preventDefault();
      el.scrollLeft = next;
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    detach.current = () => el.removeEventListener("wheel", onWheel);
  }, []);
}

/** Several refs as one (a component's own ref and the one it was given). */
export function mergeRefs<T>(...refs: (Ref<T> | undefined)[]): (el: T | null) => void {
  return (el) => {
    for (const ref of refs) {
      if (typeof ref === "function") ref(el);
      else if (ref) (ref as { current: T | null }).current = el;
    }
  };
}
