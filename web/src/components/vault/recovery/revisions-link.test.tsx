import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RevisionsLink } from "./revisions-link";

let permissions: string[] = ["vault.use"];
let features: unknown = null;

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions }, features }) }));

describe("RevisionsLink", () => {
  beforeEach(() => {
    permissions = ["vault.use"];
    features = null;
  });

  it("links to one item's revisions, its visible text first in its name", () => {
    render(<RevisionsLink entityType="quality_profile" entityId="q1" what="“Lossless”" />);
    const link = screen.getByRole("link", { name: "History of “Lossless”" });
    expect(link.getAttribute("href")).toBe("/vault/revisions?entity_type=quality_profile&entity_id=q1");
  });

  it("is hidden without vault.use and from demo guests", () => {
    permissions = [];
    const view = render(<RevisionsLink entityType="theme" entityId="t1" />);
    expect(screen.queryByRole("link")).toBeNull();
    view.unmount();
    permissions = ["vault.use"];
    features = { demo: { guest: true, restricted: { vault: true } } };
    render(<RevisionsLink entityType="theme" entityId="t1" />);
    expect(screen.queryByRole("link")).toBeNull();
  });
});
