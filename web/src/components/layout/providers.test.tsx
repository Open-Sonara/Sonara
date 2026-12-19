import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { Providers } from "./providers";

let pathname = "/";
vi.mock("next/navigation", () => ({ usePathname: () => pathname }));
vi.mock("@/lib/auth/auth-provider", () => ({ AuthProvider: ({ children }: { children: ReactNode }) => <div data-testid="auth">{children}</div> }));
vi.mock("./maintenance", () => ({ MaintenanceListener: () => <i data-testid="maintenance" /> }));
vi.mock("./pwa", () => ({ ServiceWorkerManager: () => <i data-testid="worker" /> }));
vi.mock("@/components/player/audio-engine", () => ({ AudioEngine: () => <i data-testid="player" /> }));

const PARTS = ["auth", "maintenance", "worker", "player"];

describe("the providers around every page", () => {
  it("gives the app its sign-in, maintenance screen, service worker and player", () => {
    pathname = "/blends";
    render(<Providers>page</Providers>);
    for (const id of PARTS) expect(screen.getByTestId(id)).toBeInTheDocument();
  });

  it.each(["/blend-guest", "/shared"])("leaves all of them out on %s, for people without an account", (path) => {
    pathname = path;
    render(<Providers>page</Providers>);
    expect(screen.getByText("page")).toBeInTheDocument();
    for (const id of PARTS) expect(screen.queryByTestId(id)).toBeNull();
  });
});
