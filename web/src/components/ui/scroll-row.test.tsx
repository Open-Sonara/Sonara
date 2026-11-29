import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ScrollRow } from "./scroll-row";

function setup(scrollLeft: number) {
  const utils = render(
    <ScrollRow label="Related artists">
      <li>One</li>
      <li>Two</li>
    </ScrollRow>,
  );
  const list = screen.getByRole("list", { name: "Related artists" });
  Object.defineProperties(list, {
    scrollWidth: { configurable: true, value: 1000 },
    clientWidth: { configurable: true, value: 400 },
    scrollLeft: { configurable: true, writable: true, value: scrollLeft },
  });
  const scrollBy = vi.fn();
  list.scrollBy = scrollBy as unknown as typeof list.scrollBy;
  fireEvent.scroll(list);
  return { ...utils, list, scrollBy };
}

describe("ScrollRow", () => {
  it("shows a forward button at the start and pages forward by most of the visible width", () => {
    const { scrollBy } = setup(0);
    expect(screen.queryByRole("button", { name: "Back: Related artists" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Forward: Related artists" }));
    expect(scrollBy).toHaveBeenCalledWith(expect.objectContaining({ left: 320 }));
  });

  it("shows both buttons in the middle and only back at the end", () => {
    const { list } = setup(300);
    expect(screen.getByRole("button", { name: "Back: Related artists" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Forward: Related artists" })).toBeInTheDocument();
    list.scrollLeft = 600;
    fireEvent.scroll(list);
    expect(screen.getByRole("button", { name: "Back: Related artists" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Forward: Related artists" })).not.toBeInTheDocument();
  });

  it("shows no buttons when everything fits", () => {
    render(
      <ScrollRow label="Short">
        <li>One</li>
      </ScrollRow>,
    );
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });
});
