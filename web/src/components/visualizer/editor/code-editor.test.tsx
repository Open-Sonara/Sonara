import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CodeEditor, type CodeEditorProps } from "./code-editor";

const CODE = "vec4 draw(vec2 uv) {\n  float x = ;\n  return vec4(uv, 0.0, 1.0);\n}";

function setup(props: Partial<CodeEditorProps> = {}) {
  const onCommit = vi.fn();
  const onRun = vi.fn();
  const view = render(
    <CodeEditor label="Code" value={CODE} language="glsl" onCommit={onCommit} lines={[]} waiting={false} onRun={onRun} reference={[{ title: "Every frame", items: [{ name: "uTime", text: "Seconds since it started." }] }]} {...props} />,
  );
  const area = screen.getByRole("textbox", { name: /Code/ }) as HTMLTextAreaElement;
  return { ...view, onCommit, onRun, area };
}

describe("the code editor", () => {
  it("numbers the lines and names what the code is", () => {
    const { container } = setup();
    const gutter = container.querySelector("[aria-hidden].select-none")!;
    expect([...gutter.children].map((c) => c.textContent).filter(Boolean)).toEqual(["1", "2", "3", "4"]);
    expect(screen.getByText("Sonara shader")).toBeTruthy();
    expect(screen.getByText(/0\.1 of 64 KB/)).toBeTruthy();
  });

  it("indents with Tab, takes it back with Shift+Tab, and lets the person leave after Esc", async () => {
    const user = userEvent.setup();
    const { area } = setup();
    area.focus();
    area.setSelectionRange(0, 0);
    await user.keyboard("{Tab}");
    expect(area.value.startsWith("  vec4 draw")).toBe(true);
    expect(document.activeElement).toBe(area);
    area.setSelectionRange(0, area.value.indexOf("\n"));
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(area.value.startsWith("vec4 draw")).toBe(true);
    await user.keyboard("{Escape}{Tab}");
    // Focus goes on to the next thing on the page, here the folded reference.
    expect(document.activeElement).toBe(screen.getByText("What the code can read"));
    expect(area.value.startsWith("vec4 draw")).toBe(true);
  });

  it("writes into the document after a pause, once", async () => {
    const { area, onCommit } = setup();
    fireEvent.change(area, { target: { value: `${CODE}\n// a` } });
    fireEvent.change(area, { target: { value: `${CODE}\n// ab` } });
    expect(onCommit).not.toHaveBeenCalled();
    await waitFor(() => expect(onCommit).toHaveBeenCalledTimes(1), { timeout: 2000 });
    expect(onCommit).toHaveBeenCalledWith(`${CODE}\n// ab`);
  });

  it("marks the lines the compiler names and takes the person there", async () => {
    const user = userEvent.setup();
    const { container, area } = setup({ lines: [{ line: 2, message: "';' : syntax error" }] });
    const gutter = container.querySelector("[aria-hidden].select-none")!;
    expect(gutter.children[1].className).toMatch(/text-destructive/);
    expect(gutter.children[0].className).not.toMatch(/text-destructive/);
    expect(area.getAttribute("aria-invalid")).toBe("true");
    await user.click(screen.getByRole("button", { name: /Line 2: ';' : syntax error/ }));
    expect(document.activeElement).toBe(area);
    expect(area.selectionStart).toBe(CODE.indexOf("\n") + 1);
  });

  it("waits for Run with imported code, and says when it's too long to save", async () => {
    const user = userEvent.setup();
    const { onRun } = setup({ waiting: true, value: `${CODE}\n// ${"x".repeat(70_000)}` });
    expect(screen.getByText(/It isn.t run until you say so/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Run" }));
    expect(onRun).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/longer than 64 KB and can.t be saved/)).toBeTruthy();
  });

  it("keeps what the code can read folded under it", () => {
    setup();
    const details = screen.getByText("What the code can read").closest("details")!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("uTime");
  });
});
