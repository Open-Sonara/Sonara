import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { activeFlowSection } from "./flow-shell";
import { ExecutionStateChip, StepStateChip } from "./state-chip";

describe("state chips", () => {
  it("labels an execution state with its tone", () => {
    render(
      <>
        <ExecutionStateChip state="partial" />
        <ExecutionStateChip state="running" />
        <StepStateChip state="failed" />
      </>,
    );
    const [partial, running] = screen.getAllByTestId("execution-state");
    expect(partial).toHaveTextContent("Partially completed");
    expect(partial).toHaveAttribute("data-tone", "warning");
    expect(running).toHaveTextContent("Running");
    expect(running).toHaveAttribute("data-tone", "active");
    expect(screen.getByTestId("step-state")).toHaveTextContent("Failed");
    expect(screen.getByTestId("step-state")).toHaveAttribute("data-tone", "bad");
  });
});

describe("Flow section links", () => {
  it("highlights the section a page belongs to", () => {
    expect(activeFlowSection("/flow")).toBe("/flow");
    expect(activeFlowSection("/flow/0193a1b2")).toBe("/flow");
    expect(activeFlowSection("/flow/0193a1b2/runs")).toBe("/flow/runs");
    expect(activeFlowSection("/flow/runs/abc")).toBe("/flow/runs");
    expect(activeFlowSection("/flow/approvals")).toBe("/flow/approvals");
    expect(activeFlowSection("/flow/templates")).toBe("/flow/templates");
  });
});
