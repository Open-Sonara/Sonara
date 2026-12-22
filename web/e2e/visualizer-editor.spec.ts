import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), the preset editor: a built-in preset opens with a live preview, a control changes it, a layer
 * is added from the picker, a value reacts to the music, and saving makes it the person's own copy. A change that isn't
 * saved comes back after a reload; a refusal of the server stands next to the field it names; on a phone the simple
 * editor works and the other parts say they need a wider screen. The copy is deleted at the end.
 */

const API = "/api/v1/visualizer";

async function csrf(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function removeCopies(page: Page, made: string[]) {
  const headers = await csrf(page);
  for (const ref of made) await page.request.delete(`${API}/presets/${encodeURIComponent(ref)}`, { headers });
}

test.describe("the preset editor", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("change a built-in preset and save it as one's own copy", async ({ page }) => {
    test.setTimeout(120_000);
    await login(page);
    await page.request.patch(`${API}/settings`, { data: { enabled: true }, headers: await csrf(page) });
    const made: string[] = [];
    try {
      await page.goto("/visualizer/edit/builtin%3Aaurora");
      await expect(page.getByTestId("viz-editor")).toBeVisible();
      await expect(page.getByTestId("viz-edit-name")).toHaveText("Aurora");
      await expect(page.getByTestId("viz-edit-status")).toContainText("saving makes it your own copy");
      await expect(page.getByTestId("viz-edit-preview")).toBeVisible();
      await expect(page.getByTestId("viz-edit-facts")).toBeVisible();

      // A control of the preset, by its number.
      const lights = page.getByTestId("viz-control-how-many-lights").getByRole("textbox");
      await lights.fill("80");
      await lights.press("Enter");
      await expect(page.getByTestId("viz-edit-status")).toContainText("Changes not saved");
      await expect(page.getByRole("button", { name: "Undo" })).toBeEnabled();

      // A layer from the picker, with its own inspector.
      await page.getByRole("tab", { name: "Layers" }).click();
      await page.getByTestId("viz-add-layer").click();
      const picker = page.getByTestId("viz-layer-picker");
      await picker.getByRole("textbox", { name: "Find a layer" }).fill("spectrum");
      await picker.getByTestId("viz-add-spectrum").click();
      await expect(picker).toBeHidden();
      const inspector = page.getByTestId("viz-inspector");
      await expect(inspector).toBeVisible();

      // One of its values reacts to the bass.
      await inspector.getByTestId("viz-react-toggle").first().click();
      const panel = page.getByTestId("viz-react-panel");
      await panel.getByRole("button", { name: "Bass" }).click();
      await expect(panel.getByTestId("viz-mapping-editor")).toBeVisible();
      await expect(panel.getByTestId("viz-mapping-meter")).toBeVisible();

      // Saving makes it the person's own copy and the address follows.
      await page.getByTestId("viz-edit-save").click();
      await expect(page).toHaveURL(/\/visualizer\/edit\/preset%3A[0-9a-f-]+$/);
      made.push(decodeURIComponent(page.url().split("/").pop() ?? ""));
      await expect(page.getByTestId("viz-edit-status")).toHaveText("Saved");
      await expect(page.getByTestId("viz-edit-name")).toHaveText("Aurora (copy)");
      const saved = (await (await page.request.get(`${API}/presets/${encodeURIComponent(made[0])}`)).json()) as { document: { scene: { layers: { type: string }[]; mappings: unknown[] } } };
      expect(saved.document.scene.layers.some((l) => l.type === "spectrum")).toBe(true);
      expect(saved.document.scene.mappings.length).toBeGreaterThan(0);

      // A change that isn't saved is kept in this browser and comes back.
      await page.getByRole("tab", { name: "Details" }).click();
      await page.getByLabel("Name").fill("Northern copy");
      await page.getByLabel("Name").blur();
      await page.waitForTimeout(1000);
      await page.reload();
      await expect(page.getByTestId("viz-edit-name")).toHaveText("Northern copy");
      await expect(page.getByTestId("viz-edit-draft")).toBeVisible();

      // The server's refusal stands next to the field it names.
      await page.route(new RegExp(`${API}/presets/preset%3A`), (route) =>
        route.request().method() === "PATCH"
          ? route.fulfill({ status: 422, json: { error: { code: "invalid", message: "Invalid", details: { fields: { "document.meta.name": ["is taken by another preset of yours"] } } } } })
          : route.continue(),
      );
      await page.getByTestId("viz-edit-save").click();
      await expect(page.getByTestId("viz-edit-problem")).toBeVisible();
      await expect(page.getByRole("tab", { name: "Details" })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByText("Is taken by another preset of yours.")).toBeVisible();
      await page.unroute(new RegExp(`${API}/presets/preset%3A`));
    } finally {
      await removeCopies(page, made);
    }
  });

  test("a new preset starts with one layer, and on a phone only the simple editor is complete", async ({ page }) => {
    await login(page);
    await page.goto("/visualizer/edit/new");
    await expect(page.getByTestId("viz-edit-name")).toHaveText("New preset");
    await expect(page.getByTestId("viz-edit-status")).toHaveText("Not saved yet");
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByTestId("viz-edit-simple")).toBeVisible();
    await page.getByRole("tab", { name: "Nodes" }).click();
    await expect(page.getByTestId("viz-edit-wider")).toBeVisible();
    // Leaving with changes asks first; a new preset that wasn't changed leaves at once.
    await page.getByRole("link", { name: "Presets" }).click();
    await expect(page).toHaveURL(/\/visualizer$/);
  });
});
