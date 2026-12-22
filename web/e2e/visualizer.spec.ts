import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), foundation: the center opens from the account menu and lists the presets that come with
 * Sonara, a favorite stays one after a reload, somebody who turned the visualizer off sees why and turns it on again, and an
 * administrator finds the server's settings. Everything the spec changes is put back. The other builders have their own specs.
 */

const API = "/api/v1/visualizer";
const AURORA = `${API}/presets/builtin%3Aaurora/marks`;

async function patch(page: Page, url: string, data: object) {
  const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  expect((await page.request.patch(url, { data, headers: { "X-CSRF-Token": token } })).ok()).toBe(true);
}

test("the visualizer: presets, favorites, off and on again, the server's settings", async ({ page }) => {
  await login(page);
  await patch(page, `${API}/settings`, { enabled: true });
  await patch(page, AURORA, { favorite: false });
  try {
    await page.goto("/");
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Visualizer" }).click();
    await expect(page).toHaveURL(/\/visualizer$/);
    await expect(page.getByRole("heading", { level: 1, name: "Visualizer" })).toBeVisible();

    // Aurora may be in more than one row (used last, favorites, all of them): its first star.
    const favorite = page.getByTestId("viz-presets").getByRole("button", { name: "Favorite: Aurora", exact: true }).first();
    await favorite.click();
    await expect(favorite).toHaveAttribute("aria-pressed", "true");
    await expect.poll(async () => ((await (await page.request.get(`${API}/presets?favorite=true`)).json()) as { items: { ref: string }[] }).items.map((p) => p.ref)).toContain("builtin:aurora");
    await page.reload();
    await expect(favorite).toHaveAttribute("aria-pressed", "true");

    await patch(page, `${API}/settings`, { enabled: false });
    await page.reload();
    await expect(page.getByText("You turned the visualizer off")).toBeVisible();
    await page.getByTestId("viz-turn-on").click();
    await expect(favorite).toBeVisible();

    await page.goto("/settings/visualizer");
    await expect(page.getByRole("switch", { name: "Visualizer" })).toBeChecked();
    await expect(page.getByTestId("viz-server-save")).toBeDisabled();
  } finally {
    await patch(page, `${API}/settings`, { enabled: true });
    await patch(page, AURORA, { favorite: false });
  }
});
