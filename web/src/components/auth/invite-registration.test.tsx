import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { authApi } from "@/lib/api/endpoints";
import type { InviteCheck } from "@/lib/api/types";
import { claimName, InviteRegistration } from "./invite-registration";

vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ applySession: vi.fn() }) }));

function renderInvite(answer: InviteCheck) {
  vi.spyOn(authApi, "checkInvite").mockResolvedValue(answer);
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <InviteRegistration token="tok" />
    </QueryClientProvider>,
  );
}

const VALID: InviteCheck = { valid: true, role: "user", email: null, expires_at: null };

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("InviteRegistration", () => {
  it("says whose account a claim invitation takes over, with the imported music, and fills in its names", async () => {
    renderInvite({ ...VALID, claim: { username: "bob.builder", display_name: "Bob Builder", imported: true } });
    expect(await screen.findByRole("heading", { name: "Claim your Sonara account" })).toBeInTheDocument();
    expect(screen.getByTestId("claim-notice")).toHaveTextContent(
      "You’re claiming the account “Bob Builder” that an administrator set up with your imported music. Choose your username and password to start using it.",
    );
    expect(screen.getByLabelText("Username")).toHaveValue("bob.builder");
    expect(screen.getByLabelText(/Display name/)).toHaveValue("Bob Builder");
    expect(screen.getByRole("button", { name: "Claim account" })).toBeInTheDocument();
    expect(authApi.checkInvite).toHaveBeenCalledWith("tok");
  });

  it("doesn't speak of imported music for an account set up without a migration", async () => {
    renderInvite({ ...VALID, claim: { username: "carol", display_name: "", imported: false } });
    expect(await screen.findByTestId("claim-notice")).toHaveTextContent("You’re claiming the account “carol” that an administrator set up for you.");
    expect(screen.getByTestId("claim-notice")).not.toHaveTextContent("imported");
  });

  it("keeps an ordinary invitation as it was", async () => {
    renderInvite({ ...VALID, claim: null });
    expect(await screen.findByRole("heading", { name: "You’re invited to Sonara" })).toBeInTheDocument();
    expect(screen.queryByTestId("claim-notice")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Username")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Create account" })).toBeInTheDocument();
  });

  it("says nothing about an account when the invitation can't be used", async () => {
    renderInvite({ valid: false, role: null, email: null, expires_at: null, claim: null });
    expect(await screen.findByRole("heading", { name: "This invite isn’t valid" })).toBeInTheDocument();
    expect(screen.queryByTestId("claim-notice")).not.toBeInTheDocument();
  });

  it("names the account by its display name, else its username", () => {
    expect(claimName({ username: "bob.builder", display_name: "Bob Builder" })).toBe("Bob Builder");
    expect(claimName({ username: "bob.builder", display_name: "  " })).toBe("bob.builder");
  });
});
