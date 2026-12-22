import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), U4: timelines. A song's menu leads to "Make a timeline"; the editor takes a marker of
 * one's own, a preset track with a key, moves the marker with the keyboard, undoes, saves and survives a reload; the
 * list switches it off and deletes it. A file goes out and comes back in. Saving a picture is offered from the preview.
 * Everything the spec makes is deleted again.
 */

const API = "/api/v1/visualizer";

async function csrf(page: Page) {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function firstTrack(page: Page) {
  const { items } = (await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] };
  return items[0];
}

async function remove(page: Page, ids: string[]) {
  const headers = { "X-CSRF-Token": await csrf(page) };
  for (const id of ids) await page.request.delete(`${API}/timelines/${id}`, { headers });
}

test("a timeline from a song's menu: markers, a preset track, keyboard, undo, save", async ({ page }) => {
  await login(page);
  test.skip((await waitForLibrary(page.request, 1)) < 1, "Needs a song. Set E2E_LIBRARY_PATH when running the setup project.");
  const track = await firstTrack(page);
  const made: string[] = [];
  try {
    await page.goto(`/visualizer/timelines/new?track=${track.id}`);
    await page.getByTestId("viz-new-timeline-make").click();
    await expect(page).toHaveURL(/\/visualizer\/timelines\/[0-9a-f-]{36}$/);
    made.push(page.url().split("/").pop()!);
    await expect(page.getByTestId("viz-timeline-strip")).toBeVisible();
    await expect(page.getByTestId("viz-timeline-save")).toBeDisabled();

    const name = unique("E2E timeline");
    await page.getByTestId("viz-timeline-name").fill(name);
    await page.getByTestId("viz-timeline-add-marker").click();
    const form = page.getByTestId("viz-entry-form");
    await expect(form).toBeVisible();
    await form.getByTestId("viz-marker-time").fill("0:02");
    await form.getByTestId("viz-marker-time").press("Enter");
    await form.getByTestId("viz-marker-name").fill("Opening");

    await page.getByTestId("viz-timeline-add-track").click();
    await page.getByTestId("viz-target-picker").getByTestId("viz-target-option").filter({ hasText: "Preset" }).first().click();
    await expect(page.locator('[data-testid="viz-timeline-lane"][data-track="preset"]')).toBeVisible();
    await expect(page.getByTestId("viz-timeline-key")).toHaveCount(1);

    // The marker moves a second later with the keyboard, and undo puts it back.
    const marker = page.getByTestId("viz-timeline-marker").filter({ hasText: "Opening" });
    await marker.focus();
    await page.keyboard.press("Shift+ArrowRight");
    await expect(marker).toHaveAttribute("aria-label", /at 0:03/);
    await page.getByTestId("viz-timeline-undo").click();
    await expect(marker).toHaveAttribute("aria-label", /at 0:02/);

    await page.getByTestId("viz-timeline-save").click();
    await expect(page.getByTestId("viz-timeline-save")).toHaveText(/Saved/);
    await page.reload();
    await expect(page.getByTestId("viz-timeline-marker").filter({ hasText: "Opening" })).toBeVisible();
    await expect(page.getByTestId("viz-timeline-name")).toHaveValue(name);

    // The same in the list of everything: the marker and the preset's key (where the server has FFmpeg, the stored
    // analysis's proposals are listed too).
    await page.getByTestId("viz-timeline-list-toggle").click();
    await expect(page.getByTestId("viz-entry-list").getByTestId("viz-entry-row").filter({ hasNotText: "Proposal" })).toHaveCount(2);

    // The list: switched off, then deleted.
    await page.goto("/visualizer/timelines");
    const row = page.getByTestId("viz-timeline-row").filter({ hasText: name });
    await expect(row).toBeVisible();
    await row.getByTestId("viz-timeline-enabled").click();
    await expect(row.getByTestId("viz-timeline-enabled")).toHaveAttribute("aria-checked", "false");
    await row.getByTestId("viz-timeline-actions").click();
    await page.getByRole("menuitem", { name: /Delete/ }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(row).toHaveCount(0);
    made.length = 0;
  } finally {
    await remove(page, made);
  }
});

test("a timeline goes out as a file and comes back in", async ({ page }) => {
  await login(page);
  test.skip((await waitForLibrary(page.request, 1)) < 1, "Needs a song.");
  const track = await firstTrack(page);
  const headers = { "X-CSRF-Token": await csrf(page) };
  const created = (await (await page.request.post(`${API}/timelines`, { data: { track_id: track.id, name: unique("E2E file") }, headers })).json()) as { timeline: { id: string; name: string } };
  const made = [created.timeline.id];
  try {
    const file = (await (await page.request.get(`${API}/timelines/${created.timeline.id}/export`)).json()) as unknown;
    await page.goto("/visualizer/timelines");
    await page.getByTestId("viz-timeline-import").click();
    const dialog = page.getByRole("dialog");
    await dialog.locator("input[type=file]").setInputFiles({ name: "night.sonara-timeline.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(file)) });
    await expect(dialog.getByRole("button", { name: "Open it" })).toBeVisible();
    await dialog.getByRole("button", { name: "Open it" }).click();
    await expect(page).toHaveURL(/\/visualizer\/timelines\/[0-9a-f-]{36}$/);
    made.push(page.url().split("/").pop()!);
    await expect(page.getByTestId("viz-timeline-strip")).toBeVisible();
  } finally {
    await remove(page, made);
  }
});

test("the preview offers saving a picture", async ({ page }) => {
  await login(page);
  test.skip((await waitForLibrary(page.request, 1)) < 1, "Needs a song.");
  const track = await firstTrack(page);
  const headers = { "X-CSRF-Token": await csrf(page) };
  const created = (await (await page.request.post(`${API}/timelines`, { data: { track_id: track.id, name: unique("E2E preview") }, headers })).json()) as { timeline: { id: string } };
  try {
    await page.goto(`/visualizer/timelines/${created.timeline.id}`);
    await page.getByTestId("viz-timeline-preview-toggle").click();
    await expect(page.getByTestId("viz-timeline-preview")).toBeVisible();
    await expect(page.getByTestId("viz-timeline-capture")).toBeEnabled({ timeout: 20_000 });
    await page.getByTestId("viz-timeline-capture").click();
    const dialog = page.getByTestId("viz-capture");
    await expect(dialog.getByRole("heading", { name: "Save a picture or clip" })).toBeVisible();
    // Either the picture can be saved here, or the dialog says why not (the lightweight picture of a browser without a graphics card).
    await expect(dialog.getByTestId("viz-capture-save").or(dialog.getByTestId("viz-capture-lite"))).toBeVisible();
    await dialog.getByRole("button", { name: "Close" }).first().click();
    await page.getByTestId("viz-timeline-preview-toggle").click();
  } finally {
    await remove(page, [created.timeline.id]);
  }
});
