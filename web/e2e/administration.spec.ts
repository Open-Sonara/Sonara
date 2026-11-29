import { readFileSync } from "node:fs";
import { deflateSync } from "node:zlib";
import { expect, request as apiRequest, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** A small valid PNG (solid colour), built by hand so the test needs no fixture file. */
function png(size = 64): Buffer {
  const crcTable = Array.from({ length: 256 }, (_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  const crc = (buf: Buffer) => {
    let c = 0xffffffff;
    for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type: string, data: Buffer) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(size * 3, 0)]);
  for (let x = 0; x < size; x++) row.set([255, 122, 69], 1 + x * 3);
  const raw = Buffer.concat(Array.from({ length: size }, () => row));
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", ihdr), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

test.describe("administration", () => {
  test("the overview shows real numbers and exports the configuration", async ({ page }) => {
    await login(page);
    const stats = (await (await page.request.get("/api/v1/library/stats")).json()) as { tracks: number };
    await page.goto("/settings/overview");
    await expect(page.getByTestId("overview-tracks")).toContainText(stats.tracks.toLocaleString("en-US"));
    await expect(page.getByTestId("overview-users")).toContainText(/\d+ of \d+ active/);
    await expect(page.getByTestId("overview-storage")).toContainText(/\d/);
    await expect(page.getByRole("region", { name: "Services" }).or(page.getByText("Services"))).toBeVisible();
    const download = page.waitForEvent("download");
    await page.getByTestId("config-export").click();
    const file = await download;
    const config = JSON.parse(readFileSync((await file.path())!, "utf8")) as Record<string, unknown>;
    expect(typeof config).toBe("object");
    expect(JSON.stringify(config)).not.toMatch(/"(client_secret|api_key|password)"\s*:\s*"[^"]+"/);
  });

  test("content restrictions: hide explicit tracks for a user, saved and enforced", async ({ page, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string }[] }).items.map((r) => r.code);
    const role = roles.includes("restricted") ? "restricted" : "user";
    const username = unique("kid");
    const password = "e2e restricted passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Restricted", roles: [role] }, headers });
    expect(created.ok(), await created.text()).toBeTruthy();
    const user = (await created.json()) as { id: string };
    try {
      await page.goto("/settings/users");
      await page.getByRole("searchbox", { name: "Search users" }).fill(username);
      // Wait for the search to finish (the name is unique): the list updating under an open menu would close it.
      await expect(page.getByRole("list", { name: "Users" }).getByRole("listitem")).toHaveCount(1);
      const row = page.getByRole("list", { name: "Users" }).getByRole("listitem").filter({ hasText: username });
      await expect(row.getByTestId("restricted-badge")).toHaveCount(0);
      await row.getByRole("button", { name: `Actions for ${username}` }).click();
      await page.getByRole("menuitem", { name: "Edit" }).click();
      const restrictions = page.getByTestId("user-restrictions");
      await restrictions.getByRole("switch", { name: "Hide explicit tracks" }).click();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(row.getByTestId("restricted-badge")).toBeVisible();

      // Round trip.
      const saved = (await (await page.request.get(`/api/v1/users/${user.id}`)).json()) as { restrictions: { hide_explicit: boolean; library_root_ids: string[] } };
      expect(saved.restrictions).toEqual({ hide_explicit: true, library_root_ids: [] });

      // Enforced by the server: the user never sees explicit tracks.
      const asUser = await apiRequest.newContext({ baseURL });
      const signIn = await asUser.post("/api/v1/auth/login", { data: { username, password } });
      expect(signIn.ok()).toBeTruthy();
      const theirs = (await (await asUser.get("/api/v1/tracks?limit=200")).json()) as { items: { explicit: boolean | null }[] };
      expect(theirs.items.filter((t) => t.explicit === true)).toEqual([]);
      const all = (await (await page.request.get("/api/v1/tracks?limit=200")).json()) as { items: { explicit: boolean | null }[] };
      const explicitCount = all.items.filter((t) => t.explicit === true).length;
      expect(theirs.items.length).toBe(all.items.length - explicitCount);
      await asUser.dispose();
    } finally {
      // Cleanup only: a slow moment of the shared stack shouldn't fail the test, so allow time and try twice.
      for (let attempt = 0; attempt < 2; attempt += 1) {
        const removed = await page.request.delete(`/api/v1/users/${user.id}`, { headers, timeout: 60_000 }).catch(() => null);
        if (removed && (removed.ok() || removed.status() === 404)) break;
      }
    }
  });

  test("playlist cover upload and reset, and merging two playlists with duplicates skipped and sources deleted", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const tracks = ((await (await page.request.get("/api/v1/tracks?limit=3&sort=title")).json()) as { items: { id: string }[] }).items;
    test.skip(tracks.length < 3, "Needs three tracks.");
    const make = async (name: string, ids: string[]) => ((await (await page.request.post("/api/v1/playlists", { data: { name, track_ids: ids }, headers })).json()) as { id: string; name: string });
    const target = await make(unique("E2E merge target"), [tracks[0].id]);
    const first = await make(unique("E2E merge one"), [tracks[0].id, tracks[1].id]);
    const second = await make(unique("E2E merge two"), [tracks[1].id, tracks[2].id]);
    try {
      await page.goto(`/playlists/${target.id}`);
      // Cover: pick a PNG, see the preview, upload, then go back to the mosaic.
      await page.getByRole("button", { name: `More actions for ${target.name}` }).click();
      await page.getByRole("menuitem", { name: "Change cover…" }).click();
      const cover = page.getByTestId("cover-dialog");
      await cover.getByTestId("cover-file").setInputFiles({ name: "cover.png", mimeType: "image/png", buffer: png() });
      await expect(cover.getByTestId("cover-preview")).toBeVisible();
      await cover.getByTestId("cover-upload").click();
      await expect(page.getByText("Cover changed")).toBeVisible();
      expect(((await (await page.request.get(`/api/v1/playlists/${target.id}`)).json()) as { artwork_url: string | null }).artwork_url).toBeTruthy();
      await page.getByRole("button", { name: `More actions for ${target.name}` }).click();
      await page.getByRole("menuitem", { name: "Change cover…" }).click();
      await cover.getByRole("button", { name: "Use generated cover" }).click();
      await expect(page.getByText("Using the generated cover")).toBeVisible();
      expect(((await (await page.request.get(`/api/v1/playlists/${target.id}`)).json()) as { artwork_url: string | null }).artwork_url).toBeNull();

      // Merge the other two in, skipping duplicates and deleting them afterwards.
      await page.getByRole("button", { name: `More actions for ${target.name}` }).click();
      await page.getByRole("menuitem", { name: "Merge playlists into this…" }).click();
      const merge = page.getByTestId("merge-dialog");
      await merge.getByRole("checkbox", { name: first.name }).click();
      await merge.getByRole("checkbox", { name: second.name }).click();
      await expect(merge.getByRole("switch", { name: "Skip songs already in the playlist" })).toBeChecked();
      await merge.getByTestId("merge-delete").click();
      await merge.getByTestId("merge-submit").click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Merge and delete" }).click();
      await expect(page.getByText(/Added 2 tracks · 2 already there were skipped · 2 playlists deleted/)).toBeVisible();
      await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(3);
      expect((await page.request.get(`/api/v1/playlists/${first.id}`)).status()).toBe(404);
      expect((await page.request.get(`/api/v1/playlists/${second.id}`)).status()).toBe(404);
      await expect(page.getByTestId("sidebar-playlists")).not.toContainText(first.name);
      // Filter by genre: the request carries genre_id, and "Clear filters" brings every entry back.
      const genreBox = page.getByRole("combobox", { name: "Filter by genre" });
      await genreBox.click();
      const options = page.getByRole("option");
      if ((await options.count()) > 1) {
        const filtered = page.waitForResponse((r) => r.url().includes(`/playlists/${target.id}/entries`) && r.url().includes("genre_id="));
        await options.nth(1).click();
        expect((await filtered).ok()).toBeTruthy();
        await page.getByRole("button", { name: "Clear filters" }).click();
        await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(3);
      } else {
        await page.keyboard.press("Escape");
      }
      await page.getByRole("tab", { name: "Activity" }).click();
      await expect(page.getByTestId("playlist-activity")).toContainText("You merged in");
      await expect(page.getByTestId("playlist-activity")).toContainText("You went back to the generated cover");
    } finally {
      for (const p of [target, first, second]) await page.request.delete(`/api/v1/playlists/${p.id}`, { headers });
    }
  });
});
