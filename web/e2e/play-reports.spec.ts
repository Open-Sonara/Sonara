import { expect, test, type Page, type Request } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/** Phase 43: what the player tells the server about a play, and plays the server couldn't be told about right away. */

interface Report {
  client_event_id: string;
  final: boolean;
  [field: string]: unknown;
}

const isReport = (request: Request) => request.method() === "POST" && request.url().endsWith("/api/v1/playback/events");
const isFinal = (request: Request) => isReport(request) && (request.postDataJSON() as Report).final;

/** Plays an album's first song for a moment; false when there's no album whose songs decode. */
async function playFirstSong(page: Page): Promise<boolean> {
  const album = await findAlbum(page.request, 2); // the one-track fixture album holds a stub file
  if (!album) return false;
  await page.goto(`/albums/${album.id}`);
  await page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first().dblclick();
  await expect
    .poll(() => page.evaluate(() => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')].some((a) => !a.paused && a.currentTime > 0.5)), { timeout: 20_000 })
    .toBe(true);
  return true;
}

async function pause(page: Page) {
  const button = page.getByTestId("player-bar").getByTestId("player-play-pause");
  if ((await button.getAttribute("aria-label")) === "Pause") await button.click();
}

test.describe("reports of plays", () => {
  test("say how long a song was heard, from where and on what", async ({ page }) => {
    await login(page);
    const report = page.waitForRequest(isFinal, { timeout: 60_000 });
    test.skip(!(await playFirstSong(page)), "Needs an album with two tracks.");
    await page.getByTestId("player-bar").getByRole("button", { name: "Next", exact: true }).click();
    const request = await report;
    const body = request.postDataJSON() as Report;
    expect(body).toMatchObject({ schema_version: 2, client: "web", source_kind: "library", offline: false, start_position_ms: 0 });
    for (const field of ["played_ms", "wall_ms", "covered_ms", "end_position_ms"]) expect(body[field], field).toBeGreaterThan(400);
    expect((await (await request.response())!.json()) as object).toMatchObject({ recorded: true });
    await pause(page);
  });

  test("wait on the device while the server can't be reached, and are sent after a reload", async ({ page }) => {
    test.setTimeout(90_000);
    await login(page);
    const lost: string[] = [];
    await page.route("**/api/v1/playback/events**", async (route) => {
      const request = route.request();
      if (isFinal(request)) lost.push((request.postDataJSON() as Report).client_event_id);
      await route.abort("connectionrefused");
    });
    test.skip(!(await playFirstSong(page)), "Needs an album with two tracks.");
    await page.getByTestId("player-bar").getByRole("button", { name: "Next", exact: true }).click();
    await expect.poll(() => lost.length, { timeout: 60_000 }).toBeGreaterThan(0);
    await pause(page);

    await page.unroute("**/api/v1/playback/events**");
    const batch = page.waitForResponse((r) => r.url().endsWith("/api/v1/playback/events/batch"));
    await page.reload();
    const answer = (await (await batch).json()) as { results: { client_event_id: string; status: string }[] };
    expect(answer.results).toContainEqual(expect.objectContaining({ client_event_id: lost[0], status: "recorded" }));
  });
});
