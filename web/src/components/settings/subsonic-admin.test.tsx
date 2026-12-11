import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SubsonicAdminCredential, SubsonicSettings } from "@/lib/api/types";
import { SubsonicCredentialsAdmin, SubsonicSettingsFields } from "./subsonic-admin";

const auth = vi.hoisted(() => ({ permissions: ["system.manage", "users.manage"] as string[] }));
const api = vi.hoisted(() => ({ mine: vi.fn(), create: vi.fn(), revoke: vi.fn(), everyone: vi.fn(), revokeAny: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: auth.permissions }), useAuth: () => ({ features: null }) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/api/endpoints", () => ({ subsonicApi: api }));

function adminCredential(over: Partial<SubsonicAdminCredential> = {}): SubsonicAdminCredential {
  return {
    id: "c1",
    kind: "password",
    name: "Phone",
    hint: "7QX2",
    created_at: "2026-12-01T10:00:00Z",
    last_used_at: new Date(Date.now() - 60_000).toISOString(),
    last_client: "DSub",
    revoked_at: null,
    user_id: "u1",
    username: "bob",
    display_name: "Bob Builder",
    last_ip: "203.0.113.7",
    ...over,
  };
}

function wrap(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  auth.permissions = ["system.manage", "users.manage"];
  api.revokeAny.mockResolvedValue(undefined);
});

describe("SubsonicSettingsFields", () => {
  function Harness({ initial, onValue }: { initial: SubsonicSettings; onValue: (v: SubsonicSettings) => void }) {
    const [value, setValue] = useState(initial);
    return (
      <SubsonicSettingsFields
        value={value}
        errors={{}}
        onChange={(updater) =>
          setValue((current) => {
            const next = updater(current);
            onValue(next);
            return next;
          })
        }
      />
    );
  }

  it("switches Subsonic apps and token sign-in, explaining what token sign-in costs", async () => {
    const user = userEvent.setup();
    const onValue = vi.fn();
    render(<Harness initial={{ enabled: true, token_auth: true }} onValue={onValue} />);
    const enabled = screen.getByRole("switch", { name: "Allow Subsonic apps" });
    const token = screen.getByRole("switch", { name: "Accept token sign-in" });
    expect(enabled).toBeChecked();
    expect(token).toHaveAccessibleDescription(/Older apps need it\..*weaker proof of the password/);
    await user.click(enabled);
    expect(onValue).toHaveBeenLastCalledWith({ enabled: false, token_auth: true });
    await user.click(token);
    expect(onValue).toHaveBeenLastCalledWith({ enabled: false, token_auth: false });
  });
});

describe("SubsonicCredentialsAdmin", () => {
  it("lists everyone's credentials with the app and address that last used them, and revokes after confirming", async () => {
    const user = userEvent.setup();
    api.everyone.mockResolvedValue({ items: [adminCredential(), adminCredential({ id: "c2", kind: "api_key", name: "Old key", username: "carol", display_name: "", revoked_at: "2026-12-05T10:00:00Z", last_used_at: null, last_client: null, last_ip: null })], next_cursor: null });
    wrap(<SubsonicCredentialsAdmin />);
    const rows = await screen.findAllByTestId("subsonic-admin-credential");
    expect(api.everyone).toHaveBeenCalledWith({ cursor: null, limit: 50 });
    expect(rows[0]).toHaveTextContent("Bob Builder");
    expect(rows[0]).toHaveTextContent("@bob");
    expect(rows[0]).toHaveTextContent("App password");
    expect(rows[0]).toHaveTextContent("••••7QX2");
    expect(rows[0]).toHaveTextContent(/in DSub from 203\.0\.113\.7/);
    expect(rows[1]).toHaveTextContent("carol");
    expect(rows[1]).toHaveTextContent("Revoked");
    expect(rows[1]).toHaveTextContent("never used");

    await user.click(within(rows[0]).getByRole("button", { name: "Revoke Phone of bob" }));
    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent("Revoke “Phone” of @bob?");
    await user.click(within(confirm).getByRole("button", { name: "Revoke app password" }));
    expect(api.revokeAny).toHaveBeenCalledWith("c1");

    await user.click(within(rows[1]).getByRole("button", { name: "Delete Old key of carol" }));
    await waitFor(() => expect(api.revokeAny).toHaveBeenCalledWith("c2"));
  });

  it("loads more pages", async () => {
    const user = userEvent.setup();
    api.everyone.mockResolvedValueOnce({ items: [adminCredential()], next_cursor: "next" }).mockResolvedValueOnce({ items: [adminCredential({ id: "c3", name: "Laptop" })], next_cursor: null });
    wrap(<SubsonicCredentialsAdmin />);
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Laptop")).toBeInTheDocument();
    expect(api.everyone).toHaveBeenLastCalledWith({ cursor: "next", limit: 50 });
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("says when nobody has any", async () => {
    api.everyone.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<SubsonicCredentialsAdmin />);
    expect(await screen.findByText("No app passwords or API keys yet")).toBeInTheDocument();
  });

  it("isn't shown, and asks nothing, without users.manage", () => {
    auth.permissions = ["system.manage"];
    const { container } = wrap(<SubsonicCredentialsAdmin />);
    expect(container).toBeEmptyDOMElement();
    expect(api.everyone).not.toHaveBeenCalled();
  });
});
