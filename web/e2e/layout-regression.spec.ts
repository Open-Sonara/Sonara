import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/** A ~150-character path with no break opportunities. */
const LONG_PATH = `/music/${"Very_Long_Folder_Name_Without_Spaces_".repeat(4)}Archive_2024_Lossless`.slice(0, 150);

/** Replaces the library roots response with one long-path root (layout fixture only). */
async function serveLongPathRoot(page: Page) {
  await page.route("**/api/v1/library/roots", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            id: "00000000-0000-7000-8000-000000000001",
            name: "Long path fixture",
            path: LONG_PATH,
            read_only: true,
            managed: false,
            enabled: true,
            excluded_patterns: [],
            created_at: "2026-11-27T00:00:00Z",
            updated_at: "2026-11-27T00:00:00Z",
            last_scan_started_at: null,
            last_scan_completed_at: null,
            health: { exists: true, readable: true, writable: false, free_bytes: 1e12, total_bytes: 2e12 },
          },
        ],
      }),
    });
  });
}

async function horizontalOverflow(page: Page) {
  return page.evaluate(() => {
    const main = document.getElementById("main");
    return {
      document: document.documentElement.scrollWidth - window.innerWidth,
      main: main ? main.scrollWidth - main.clientWidth : 0,
    };
  });
}

test.describe("long library paths never widen the layout", () => {
  test.use({ viewport: { width: 360, height: 780 } });

  test("home and settings at 360px", async ({ page }) => {
    await serveLongPathRoot(page);
    await login(page);

    const card = page.getByTestId("home-library-folders");
    await expect(card).toBeVisible();
    const path = card.getByTestId("path-text");
    await expect(path).toHaveAttribute("title", LONG_PATH);
    expect(await horizontalOverflow(page)).toEqual({ document: 0, main: 0 });

    const cardBox = (await card.boundingBox())!;
    const pathBox = (await path.boundingBox())!;
    expect(pathBox.x + pathBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 0.5);

    await page.goto("/settings/library");
    await expect(page.getByRole("list", { name: "Library folders" })).toContainText("Long path fixture");
    expect(await horizontalOverflow(page)).toEqual({ document: 0, main: 0 });
  });
});

test.describe("long library paths on desktop", () => {
  test.use({ viewport: { width: 1280, height: 800 }, isMobile: false, hasTouch: false });

  test("the path stays inside the Library folders card", async ({ page }) => {
    await serveLongPathRoot(page);
    await login(page);
    const card = page.getByTestId("home-library-folders");
    const path = card.getByTestId("path-text");
    await expect(path).toBeVisible();
    const cardBox = (await card.boundingBox())!;
    const pathBox = (await path.boundingBox())!;
    expect(pathBox.x + pathBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 0.5);
    expect(await horizontalOverflow(page)).toEqual({ document: 0, main: 0 });
  });
});
