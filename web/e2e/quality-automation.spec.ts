import { writeFile } from "node:fs/promises";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";
import { csrf, deleteWorkflow, getWorkflow } from "./flow-helpers";

/**
 * Phase 36 (Sonara Quality), collections and automation: a collection's quality state on the real server ("Not
 * applicable" without a quality profile; with one, owned recordings below the quality wanted stay owned and are
 * listed by the quality filter), and a Sonara Quality workflow template imported through the review, arriving
 * switched off and publishing. "Ask for better versions" isn't clicked: it needs Quality's upgrade watchlist, which
 * another part of Phase 36 delivers. Each test removes what it made.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

interface Coverage {
  applicable: number;
  preferred: number;
  acceptable: number;
  temporary: number;
  below_quality: number;
  not_assessable: number;
  not_applicable: number;
}

/** The Weekly Quality Report template from Sonara Templates (`weekly-quality-report.sonara-flow.json`). Its
 * min_sonara (1.8.0) is left out here: the stack may run the branch's version before the release. */
function weeklyQualityReport(name: string) {
  return {
    format: "sonara-flow",
    format_version: 1,
    name,
    description: "Every Monday morning, a quality report for the last week, counted from Quality's history, sent as a notification.",
    version: "1.0.0",
    author: "Zoey Hart",
    scope: "personal",
    graph: {
      schema: 1,
      nodes: [
        { id: "weekly", type: "trigger.schedule", label: "Every Monday", position: { x: 0, y: 0 }, config: { mode: "weekly", days: ["mon"], time: "08:00", timezone: "UTC" }, group: null, disabled: false },
        { id: "report", type: "action.quality.report", label: "Sum up the week", position: { x: 300, y: 0 }, config: { period: "week", send: true }, group: null, disabled: false },
      ],
      edges: [{ id: "e1", source: "weekly", source_port: "out", target: "report", target_port: "in" }],
      groups: [],
      notes: [{ id: "note1", text: "Set the schedule's time zone to yours.", position: { x: 0, y: -220 }, size: { w: 420, h: 80 } }],
      variables: [],
    },
    options: {},
    requires: { permissions: ["quality.use"], modules: [] },
    needs_setup: [],
  };
}

test.describe("Sonara Quality in Collections and Flow", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("a collection's quality: Not applicable without a profile, then owned recordings judged and filtered", async ({ page }) => {
    await waitForLibrary(page.request, 2);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const tracks = (await (await page.request.get("/api/v1/tracks?limit=2")).json()) as { items: { id: string; title: string }[] };
    let collectionId: string | null = null;
    let profileId: string | null = null;
    try {
      const created = await page.request.post("/api/v1/collections", { data: { kind: "recording_set", name: unique("E2E quality") }, headers });
      expect(created.status(), await created.text()).toBe(201);
      collectionId = ((await created.json()) as { id: string }).id;
      const added = await page.request.post(`/api/v1/collections/${collectionId}/requirements`, { data: { items: tracks.items.map((t) => ({ track_id: t.id })) }, headers });
      expect(added.status(), await added.text()).toBe(201);

      // No quality profile: quality is "Not applicable", never 100 %.
      await page.goto(`/collections/${collectionId}`);
      const card = page.getByTestId("collection-quality");
      await expect(card.getByTestId("collection-quality-summary")).toHaveText("Not applicable");
      await expect(card.getByTestId("collection-quality-profile")).toContainText("No quality profile");
      await expect(card.getByTestId("collection-quality-parts")).toHaveCount(0);

      // A monitoring profile asking for lossless: switching to it judges the owned recordings again at once.
      const profile = await page.request.post("/api/v1/collection-profiles", { data: { name: unique("E2E lossless"), settings: { quality: { lossless: true } } }, headers });
      expect(profile.status(), await profile.text()).toBe(201);
      profileId = ((await profile.json()) as { id: string }).id;
      const patched = await page.request.patch(`/api/v1/collections/${collectionId}`, { data: { profile_id: profileId }, headers });
      expect(patched.ok(), await patched.text()).toBeTruthy();
      const stats = (await (await page.request.get(`/api/v1/collections/${collectionId}/statistics`)).json()) as {
        ownership: { percent: number | null };
        quality_coverage: Coverage;
        quality_profile: { applicable: boolean; source: string | null };
      };
      // Quality never takes ownership away: every recording stays owned, whatever its quality.
      expect(stats.ownership.percent).toBe(100);
      expect(stats.quality_profile).toMatchObject({ applicable: true, source: "legacy" });
      const coverage = stats.quality_coverage;
      expect(coverage.applicable).toBe(tracks.items.length);

      await page.reload();
      await expect(card.getByTestId("collection-quality-summary")).toHaveText(`${coverage.preferred} of ${coverage.applicable} at the preferred quality`);
      await expect(card.getByTestId("collection-quality-profile")).toContainText("own rules");
      if (coverage.below_quality > 0) {
        // CI's library is MP3: every recording is below the quality wanted, and still owned.
        await expect(card.getByTestId("collection-quality-below_quality")).toHaveText(`${coverage.below_quality} below the quality wanted`);
        await expect(card.getByText("still count as owned")).toBeVisible();
      }
      await expect(card.getByTestId("collection-quality-upgrade")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="collection-quality"]');

      // The quality filter lists the owned recordings it matches.
      const listed = page.waitForResponse((r) => r.url().includes(`/api/v1/collections/${collectionId}/requirements`) && r.url().includes("quality=below_minimum"));
      await card.getByTestId("collection-quality-filter").click();
      await page.getByRole("option", { name: "Below the quality wanted" }).click();
      expect((await listed).ok()).toBeTruthy();
      if (coverage.below_quality > 0) {
        const list = card.getByTestId("collection-quality-list");
        await expect(list.getByRole("listitem")).toHaveCount(coverage.below_quality);
        await expect(list).toContainText("Below the quality wanted");
      } else {
        await expect(card.getByTestId("collection-quality-list-empty")).toBeVisible();
      }
    } finally {
      if (collectionId) await page.request.delete(`/api/v1/collections/${collectionId}`, { headers });
      if (profileId) await page.request.delete(`/api/v1/collection-profiles/${profileId}`, { headers });
    }
  });

  test("a quality workflow template: the review, switched off and unpublished, then it publishes", async ({ page }, testInfo) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const name = unique("E2E weekly quality report");
    const path = testInfo.outputPath("weekly-quality-report.sonara-flow.json");
    await writeFile(path, JSON.stringify(weeklyQualityReport(name), null, 2), "utf8");
    let importedId: string | null = null;
    try {
      await page.goto("/flow");
      await page.getByTestId("flow-new").click();
      await page.getByRole("menuitem", { name: "Import a file…" }).click();
      const dialog = page.getByTestId("flow-import-dialog");
      await dialog.getByTestId("flow-import-input").setInputFiles(path);
      await expect(dialog.getByTestId("flow-import-file")).toContainText(name);
      const imported = page.waitForResponse((r) => r.url().endsWith("/api/v1/flow/import") && r.request().method() === "POST");
      await dialog.getByRole("button", { name: "Import" }).click();
      const answer = (await (await imported).json()) as { workflow: { id: string } };
      importedId = answer.workflow.id;
      const review = dialog.getByTestId("flow-import-review");
      await expect(review.getByTestId("review-permissions")).toContainText("quality.use");
      await expect(review.getByTestId("review-setup")).toHaveCount(0);

      // It arrived switched off and unpublished, with the report step as the template has it.
      expect(await getWorkflow(page.request, importedId)).toMatchObject({ enabled: false, version: null });
      await dialog.getByRole("link", { name: "Open to review" }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/${importedId}$`));
      const editor = page.getByTestId("flow-editor");
      await expect(editor.getByTestId("flow-node")).toHaveCount(2);
      await expect(editor.getByTestId("flow-node").filter({ hasText: "Sum up the week" })).toBeVisible();

      // Nothing needs choosing, so it publishes; it stays off until it's turned on.
      const published = await page.request.post(`/api/v1/flow/workflows/${importedId}/publish`, { headers });
      expect(published.ok(), await published.text()).toBeTruthy();
      expect((await getWorkflow(page.request, importedId)).enabled).toBe(false);
    } finally {
      await deleteWorkflow(page, importedId);
    }
  });
});
