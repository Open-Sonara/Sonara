import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { MenuSheet, sheetKit, useLongPress } from "./menu-sheet";

function Menu({ onPlay, onRate }: { onPlay: () => void; onRate: (n: number) => void }) {
  const [open, setOpen] = useState(true);
  const kit = sheetKit;
  return (
    <>
      <span data-testid="state">{open ? "open" : "closed"}</span>
      <MenuSheet open={open} onOpenChange={setOpen} title="Song" description="Artist">
        <kit.Item onSelect={onPlay}>Play next</kit.Item>
        <kit.Item disabled onSelect={onPlay}>
          Unavailable
        </kit.Item>
        <kit.Separator />
        <kit.Sub>
          <kit.SubTrigger>Rate</kit.SubTrigger>
          <kit.SubContent>
            {[1, 2].map((n) => (
              <kit.Item key={n} onSelect={() => onRate(n)}>
                {`${n} stars`}
              </kit.Item>
            ))}
          </kit.SubContent>
        </kit.Sub>
      </MenuSheet>
    </>
  );
}

describe("menus as bottom sheets", () => {
  it("runs a row and closes, and opens submenus in place", async () => {
    const onPlay = vi.fn();
    const onRate = vi.fn();
    render(<Menu onPlay={onPlay} onRate={onRate} />);
    expect(screen.getByRole("dialog")).toHaveTextContent("Song");
    expect(screen.getByRole("button", { name: "Unavailable" })).toBeDisabled();
    const rate = screen.getByRole("button", { name: "Rate" });
    expect(rate).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "2 stars" })).toBeNull();
    await userEvent.click(rate);
    expect(rate).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(screen.getByRole("button", { name: "2 stars" }));
    expect(onRate).toHaveBeenCalledWith(2);
    expect(screen.getByTestId("state")).toHaveTextContent("closed");
  });

  it("closes after running an ordinary row", async () => {
    const onPlay = vi.fn();
    render(<Menu onPlay={onPlay} onRate={() => undefined} />);
    await userEvent.click(screen.getByRole("button", { name: "Play next" }));
    expect(onPlay).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("state")).toHaveTextContent("closed");
  });
});

function Pressable({ enabled, onOpen }: { enabled: boolean; onOpen: () => void }) {
  const handlers = useLongPress(onOpen, enabled);
  return (
    <div data-testid="row" {...handlers}>
      row
    </div>
  );
}

describe("touch and hold", () => {
  it("opens after holding still, not when moving, and on right-click", () => {
    vi.useFakeTimers();
    const onOpen = vi.fn();
    render(<Pressable enabled onOpen={onOpen} />);
    const row = screen.getByTestId("row");
    fireEvent.pointerDown(row, { pointerType: "touch", clientX: 10, clientY: 10 });
    fireEvent.pointerMove(row, { pointerType: "touch", clientX: 10, clientY: 40 });
    vi.advanceTimersByTime(600);
    expect(onOpen).not.toHaveBeenCalled();
    fireEvent.pointerDown(row, { pointerType: "touch", clientX: 10, clientY: 10 });
    vi.advanceTimersByTime(600);
    expect(onOpen).toHaveBeenCalledTimes(1);
    fireEvent.pointerDown(row, { pointerType: "mouse", clientX: 10, clientY: 10 });
    vi.advanceTimersByTime(600);
    expect(onOpen).toHaveBeenCalledTimes(1); // a mouse press is a click
    fireEvent.contextMenu(row);
    expect(onOpen).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it("does nothing when off (desktop)", () => {
    const onOpen = vi.fn();
    render(<Pressable enabled={false} onOpen={onOpen} />);
    fireEvent.contextMenu(screen.getByTestId("row"));
    expect(onOpen).not.toHaveBeenCalled();
  });
});
