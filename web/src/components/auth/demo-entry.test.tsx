import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { authApi } from "@/lib/api/endpoints";
import { ApiError } from "@/lib/api/errors";
import type { SessionResponse } from "@/lib/api/types";
import { DemoEntry, demoStartError } from "./demo-entry";

const applySession = vi.hoisted(() => vi.fn());
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ applySession }) }));

function renderEntry() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <DemoEntry />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  applySession.mockReset();
});

describe("DemoEntry", () => {
  it("is hidden when the server isn't a demo", async () => {
    const info = vi.spyOn(authApi, "demo").mockResolvedValue({ enabled: false, guest_hours: null, restricted: {} });
    renderEntry();
    await waitFor(() => expect(info).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /Try the demo/ })).not.toBeInTheDocument();
  });

  it("offers the demo with its duration and signs the new guest in", async () => {
    vi.spyOn(authApi, "demo").mockResolvedValue({ enabled: true, guest_hours: 3, restricted: { uploads: "Uploading files" } });
    const session = { user: { id: "g1" }, csrf_token: "x" } as unknown as SessionResponse;
    const start = vi.spyOn(authApi, "startDemo").mockResolvedValue(session);
    const user = userEvent.setup();
    renderEntry();
    await user.click(await screen.findByRole("button", { name: "Try the demo" }));
    expect(screen.getByTestId("demo-hours")).toHaveTextContent("A temporary account for 3 hours; everything you create is removed afterwards.");
    expect(start).toHaveBeenCalled();
    await waitFor(() => expect(applySession).toHaveBeenCalledWith(session));
  });

  it("shows the server's message when the demo is full", async () => {
    vi.spyOn(authApi, "demo").mockResolvedValue({ enabled: true, guest_hours: 1, restricted: {} });
    vi.spyOn(authApi, "startDemo").mockRejectedValue(new ApiError({ status: 503, code: "service_unavailable", message: "The demo is full right now. Try again in a few minutes." }));
    const user = userEvent.setup();
    renderEntry();
    expect(await screen.findByTestId("demo-hours")).toHaveTextContent("A temporary account for 1 hour;");
    await user.click(screen.getByRole("button", { name: "Try the demo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The demo is full right now. Try again in a few minutes.");
    expect(applySession).not.toHaveBeenCalled();
  });

  it("waits out Retry-After on 429", async () => {
    vi.spyOn(authApi, "demo").mockResolvedValue({ enabled: true, guest_hours: 3, restricted: {} });
    vi.spyOn(authApi, "startDemo").mockRejectedValue(new ApiError({ status: 429, code: "rate_limited", message: "Too many attempts. Try again in 1800 seconds.", retryAfterSeconds: 1800 }));
    const user = userEvent.setup();
    renderEntry();
    await user.click(await screen.findByRole("button", { name: "Try the demo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many demos were started from this address. Try again in 30 minutes.");
    expect(screen.getByRole("button", { name: /Try again in 30 min/ })).toBeDisabled();
  });
});

describe("demoStartError", () => {
  it("words each refusal", () => {
    // The server's own wording (in minutes) is used as it is…
    expect(demoStartError(new ApiError({ status: 429, code: "rate_limited", message: "Too many demo visits from this address. Try again in about 25 minutes.", retryAfterSeconds: 1500 }))).toBe(
      "Too many demo visits from this address. Try again in about 25 minutes.",
    );
    // …an older server's seconds are rephrased.
    expect(demoStartError(new ApiError({ status: 429, code: "rate_limited", message: "Too many attempts. Try again in 45 seconds.", retryAfterSeconds: 45 }))).toBe("Too many demos were started from this address. Try again in 45 seconds.");
    expect(demoStartError(new ApiError({ status: 404, code: "not_found", message: "This server isn't a demo." }))).toBe("The demo isn’t available on this server any more.");
    expect(demoStartError(null)).toBe("Couldn’t start the demo.");
  });
});
