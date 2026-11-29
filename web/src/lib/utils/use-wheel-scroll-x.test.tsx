import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useWheelScrollX } from "./use-wheel-scroll-x";

function Row() {
  const ref = useWheelScrollX<HTMLDivElement>();
  return <div ref={ref} data-testid="row" />;
}

function setup(scrollWidth: number, clientWidth: number) {
  const { container } = render(<Row />);
  const el = container.querySelector<HTMLElement>("[data-testid=row]")!;
  Object.defineProperty(el, "scrollWidth", { value: scrollWidth });
  Object.defineProperty(el, "clientWidth", { value: clientWidth });
  return el;
}

const wheel = (el: HTMLElement, init: WheelEventInit) => {
  const event = new WheelEvent("wheel", { bubbles: true, cancelable: true, ...init });
  el.dispatchEvent(event);
  return event;
};

describe("useWheelScrollX", () => {
  it("turns a vertical wheel into sideways scrolling, and lets the page scroll at the ends", () => {
    const el = setup(500, 200);
    const down = wheel(el, { deltaY: 120 });
    expect(el.scrollLeft).toBe(120);
    expect(down.defaultPrevented).toBe(true);
    wheel(el, { deltaY: 1000 });
    expect(el.scrollLeft).toBe(300);
    expect(wheel(el, { deltaY: 50 }).defaultPrevented).toBe(false); // at the end
    wheel(el, { deltaY: -3, deltaMode: 1 }); // lines
    expect(el.scrollLeft).toBe(252);
  });

  it("leaves rows that fit, sideways swipes and zooming alone", () => {
    expect(wheel(setup(200, 200), { deltaY: 120 }).defaultPrevented).toBe(false);
    const el = setup(500, 200);
    expect(wheel(el, { deltaX: 40, deltaY: 10 }).defaultPrevented).toBe(false);
    expect(wheel(el, { deltaY: 100, ctrlKey: true }).defaultPrevented).toBe(false);
    expect(el.scrollLeft).toBe(0);
  });
});
