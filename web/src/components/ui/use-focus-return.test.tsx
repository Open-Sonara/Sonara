import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import { Button } from "./button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./dropdown-menu";
import { useFocusReturn, useOpener } from "./use-focus-return";

function Stays({ open, onOpenChange, instead }: { open: boolean; onOpenChange: (open: boolean) => void; instead?: () => HTMLElement | null }) {
  const focus = useFocusReturn(instead);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent {...focus}>
        <DialogTitle>Settings</DialogTitle>
        <DialogDescription>Something to change.</DialogDescription>
      </DialogContent>
    </Dialog>
  );
}

function Comes({ onClose }: { onClose: () => void }) {
  const back = useOpener();
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent onCloseAutoFocus={back}>
        <DialogTitle>Rename</DialogTitle>
        <DialogDescription>A new name.</DialogDescription>
        <input aria-label="Name" autoFocus />
      </DialogContent>
    </Dialog>
  );
}

const close = async () => {
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
};

describe("where the focus goes when a dialog closes", () => {
  it("is the button it was opened with", async () => {
    function Page() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <Button onClick={() => setOpen(true)}>Open</Button>
          <Stays open={open} onOpenChange={setOpen} />
        </>
      );
    }
    render(<Page />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    await screen.findByRole("dialog", { name: "Settings" });
    await close();
    expect(screen.getByRole("button", { name: "Open" })).toHaveFocus();
  });

  it("is another place when the button is off by then", async () => {
    function Page() {
      const [open, setOpen] = useState(false);
      const [saved, setSaved] = useState(false);
      const note = useRef<HTMLParagraphElement>(null);
      const change = (next: boolean) => {
        setOpen(next);
        if (!next) setSaved(true);
      };
      return (
        <>
          <Button disabled={saved} onClick={() => setOpen(true)}>
            Save
          </Button>
          <p ref={note} tabIndex={-1}>
            What it changes
          </p>
          <Stays open={open} onOpenChange={change} instead={() => note.current} />
        </>
      );
    }
    render(<Page />);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("dialog", { name: "Settings" });
    await close();
    expect(screen.getByText("What it changes")).toHaveFocus();
  });

  it("is the menu's button when a menu's item opened it, also with a field that takes the focus", async () => {
    function Page() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button>More</Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent>
              <DropdownMenuItem onSelect={() => setOpen(true)}>Rename…</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {open && <Comes onClose={() => setOpen(false)} />}
        </>
      );
    }
    render(<Page />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename…" }));
    await screen.findByRole("dialog", { name: "Rename" });
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
    await close();
    expect(screen.getByRole("button", { name: "More" })).toHaveFocus();
  });
});
