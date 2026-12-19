import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * Phase 26, answered here: a module's slots, seek bar markers and an embed custom component. The component's page
 * implements the bridge (MODULES.md "The bridge") and is served with the sandbox policy Sonara serves component
 * files with; it writes what it receives into its own page, which the test reads through the frame.
 */

const MODULE = "io.example.e2eboard";
const NAME = "E2E Board";
const ASSET = `/api/v1/modules/${MODULE}/ui-assets/tok/board.html`;
const POLICY =
  "sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'none'; connect-src 'none'; frame-src 'none'; worker-src 'none'; manifest-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'";

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const BOARD = `<!doctype html><html><head><meta charset="utf-8"><title>Board</title></head><body>
<button id="go">Open stats</button><button id="play">Play</button><button id="store">Store</button>
<pre id="log" style="max-height:120px;overflow:auto"></pre>
<script>
var log = document.getElementById("log");
function add(t) { log.textContent += t + "\\n"; }
var next = 1, pending = {}, lastPlayback = "";
window.addEventListener("message", function (e) {
  if (e.source !== window.parent) return;
  var m = e.data;
  if (!m || m.sonara !== 1) return;
  if (m.type === "response") { var p = pending[m.id]; delete pending[m.id]; add("response:" + p + ":" + (m.ok ? "ok" : "refused:" + m.error.code)); return; }
  if (m.type === "init") add("init:" + m.protocol + ":" + m.component.module + ":" + m.component.id + ":" + m.component.target + ":" + m.theme.mode + ":" + (m.theme.tokens && m.theme.tokens.accent && m.theme.tokens.waveform_rest ? "tokens" : "no-tokens") + ":" + (m.theme.components && m.theme.components.seek_bar ? "components" : "no-components") + ":" + m.capabilities.join(","));
  else if (m.type === "playback") { var line = "playback:" + (m.track ? m.track.title : "none") + ":" + (m.playing ? "playing" : "paused"); if (line !== lastPlayback) add(line); lastPlayback = line; }
  else add(m.type);
});
function req(method, params) { var id = next++; pending[id] = method; parent.postMessage({ sonara: 1, type: "request", id: id, method: method, params: params || {} }, "*"); }
document.getElementById("go").onclick = function () { req("navigate", { path: "/stats" }); };
document.getElementById("play").onclick = function () { req("playback.play"); };
document.getElementById("store").onclick = function () { req("storage.set", { key: "notes", value: { n: 1 } }); };
parent.postMessage({ sonara: 1, type: "ready" }, "*");
parent.postMessage({ sonara: 1, type: "resize", height: 260 }, "*");
</script></body></html>`;

function extensions() {
  return {
    items: [
      {
        module: { id: MODULE, name: NAME, version: "1.0.0", health: "healthy", runtime: "remote" },
        sidebar: [],
        settings_panels: [],
        dashboard_cards: [],
        context_actions: [],
        import_providers: [],
        page_actions: [],
        discovery_sections: [],
        metadata_fields: [],
        rewind_cards: [],
        right_panels: [],
        themes: [],
        slots: [
          { id: "hello", title: "Hello", slot: "home.top", source: "/slots/hello", refresh_s: 300, context: null },
          { id: "broken", title: "Broken", slot: "home.top", source: "/slots/broken", refresh_s: 300, context: null },
          { id: "board", title: "Board", slot: "home.bottom", component: "board", refresh_s: 300, context: null },
          { id: "pressings", title: "Pressings", slot: "album.header", source: "/slots/pressings", refresh_s: 3600, context: "album_id" },
          { id: "extra", title: "Extra", slot: "player.extra", source: "/slots/extra", refresh_s: 300, context: "track_id" },
        ],
        seek_bar_markers: [{ id: "chapters", title: "Chapters", source: "/markers/chapters" }],
        components: [{ id: "board", title: "Board", description: null, target: "embed", entry: "board.html", url: ASSET, capabilities: ["navigate", "playback.state", "storage"], height: 200, permission: null }],
      },
    ],
  };
}

async function answerModule(page: Page, seen: { slotQueries: string[] }) {
  await page.route("**/api/v1/modules/extensions", (route) => json(route, extensions()));
  await page.route(new RegExp(`/api/v1/modules/${MODULE.replace(/\./g, "\\.")}/slots/`), (route) => {
    const url = new URL(route.request().url());
    seen.slotQueries.push(`${url.pathname.split("/").pop()}?${url.searchParams.toString()}`);
    if (url.pathname.endsWith("/hello")) return json(route, { title: null, blocks: [{ type: "heading", text: "Hello from a slot" }, { type: "chips", items: [{ text: "FLAC" }, { text: "Jazz", href: "/genres" }] }] });
    if (url.pathname.endsWith("/broken")) return json(route, { error: { code: "module_unavailable", message: `${NAME} is unavailable.` } }, 502);
    if (url.pathname.endsWith("/pressings")) return json(route, { blocks: [{ type: "callout", tone: "good", title: "Pressings", text: `Pressings for ${url.searchParams.get("album_id")}` }] });
    if (url.pathname.endsWith("/extra")) return json(route, { blocks: [{ type: "badge", text: "Live", tone: "good" }, { type: "text", text: "Too long for the player bar" }] });
    return json(route, { error: { code: "not_found", message: "No." } }, 404);
  });
  await page.route(new RegExp(`/api/v1/modules/${MODULE.replace(/\./g, "\\.")}/markers/chapters`), (route) =>
    json(route, { markers: [{ position_ms: 30_000, label: "Verse 2", kind: "chapter" }], ranges: [{ start_ms: 0, end_ms: 3_600_000, label: "Intro", tone: "warning" }] }),
  );
  await page.route(`**${ASSET}`, (route) =>
    route.fulfill({ status: 200, contentType: "text/html; charset=utf-8", headers: { "Content-Security-Policy": POLICY, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer" }, body: BOARD }),
  );
}

test.describe("module slots, markers and custom components (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("slots show blocks for their place (a failing one says so), and player.extra keeps to badges, links and buttons", async ({ page }) => {
    const seen = { slotQueries: [] as string[] };
    await answerModule(page, seen);
    await page.goto("/");
    const top = page.locator('[data-testid="module-slot"][data-slot-name="home.top"]').first();
    await expect(top.getByRole("heading", { name: "Hello from a slot" })).toBeVisible();
    await expect(top.getByText("FLAC")).toBeVisible();
    await expect(top.getByTestId("slot-unavailable")).toHaveText(`${NAME} is unavailable.`);
    expect(seen.slotQueries).toContain("hello?");

    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    await page.goto(`/albums/${album!.id}`);
    await expect(page.locator('[data-slot-name="album.header"]')).toContainText(`Pressings for ${album!.id}`);
    expect(seen.slotQueries).toContain(`pressings?album_id=${album!.id}`);

    await page.getByTestId("collection-play").click();
    const extra = page.getByTestId("player-bar").locator('[data-slot-name="player.extra"]');
    await expect(extra.getByText("Live")).toBeVisible();
    await expect(extra.getByText("Too long for the player bar")).toHaveCount(0);
    expect(seen.slotQueries.some((q) => q.startsWith("extra?track_id="))).toBe(true);

    // Seek bar markers: a tick and a shaded range, and screen readers hear the range.
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByTestId("seek-marker")).toHaveCount(1);
    await expect(bar.getByTestId("seek-range")).toHaveAttribute("data-tone", "warning");
    await expect(bar.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /in Intro/);
    await bar.getByRole("button", { name: "Pause" }).click().catch(() => undefined);
  });

  test("an embed component gets init and playback, may navigate, and is refused what its capabilities don't allow", async ({ page }) => {
    test.setTimeout(90_000);
    const seen = { slotQueries: [] as string[] };
    await answerModule(page, seen);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    // Something playing, so the component has playback to receive.
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    await expect(page.getByTestId("player-bar").getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });

    // In-app navigation keeps the music playing.
    await page.getByTestId("top-bar").getByRole("link", { name: "Home", exact: true }).click();
    await expect(page).toHaveURL(/\/$/);
    const frameEl = page.locator('[data-slot-name="home.bottom"]').getByTestId("component-frame");
    await expect(frameEl).toHaveAttribute("sandbox", "allow-scripts");
    await expect(frameEl).toHaveAttribute("referrerpolicy", "no-referrer");
    await expect(frameEl).toHaveAttribute("title", "Board");
    await expect(frameEl).not.toHaveAttribute("aria-hidden", "true");
    const frame = page.frameLocator('[data-slot-name="home.bottom"] [data-testid="component-frame"]');
    const log = frame.locator("#log");
    await expect(log).toContainText(`init:1:${MODULE}:board:embed:`);
    await expect(log).toContainText(":tokens:components:navigate,playback.state,storage");
    await expect(log).toContainText(/playback:.+:playing/);
    // resize (embeds only, 40–1200)
    await expect(frameEl).toHaveCSS("height", "260px");

    // Not allowed: playback.control isn't one of its capabilities.
    await frame.getByRole("button", { name: "Play" }).click();
    await expect(log).toContainText("response:playback.play:refused:not_allowed");
    await frame.getByRole("button", { name: "Store" }).click();
    await expect(log).toContainText("response:storage.set:ok");

    // A look-alike message from the page itself is ignored.
    await page.evaluate(() => window.postMessage({ sonara: 1, type: "request", id: 99, method: "navigate", params: { path: "/stats" } }, "*"));
    await page.waitForTimeout(300);
    await expect(page).toHaveURL(/\/$/);

    // navigate: a Sonara path, pushed by the router.
    await frame.getByRole("button", { name: "Open stats" }).click();
    await expect(page).toHaveURL(/\/insights$/); // Phase 43: what /stats goes to while Insights is on
    await page.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click().catch(() => undefined);
  });
});
