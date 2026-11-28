import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, titleFromRowLabel, unique } from "./helpers";

interface Track {
  id: string;
  title: string;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

function rowFor(page: Page, title: string) {
  return page.getByTestId("playlist-entries").getByTestId("track-row").filter({ hasText: title }).first();
}

async function entryMenuItems(page: Page, title: string): Promise<string[]> {
  await rowFor(page, title).getByRole("button", { name: `More actions for ${title}` }).click();
  const items = await page.getByRole("menuitem").allTextContents();
  await page.keyboard.press("Escape");
  return items.map((t) => t.trim());
}

test.describe("playlist sharing and notifications", () => {
  test("a collaborator gets notified, adds and removes their own track, and loses access when the playlist goes private", async ({ page, browser, baseURL }) => {
    await login(page);
    const token = await csrf(page);
    const headers = { "X-CSRF-Token": token };
    const album = await findAlbum(page.request, 3);
    test.skip(!album, "Needs an album with three tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: Track[] }).items;

    // A second listener, created through the admin API with a role that may edit playlists.
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const role = roles.find((r) => r.code === "user" && r.permissions.includes("playlists.create")) ?? roles.find((r) => r.permissions.includes("playlists.create") && !r.permissions.includes("users.manage"));
    test.skip(!role, "Needs a non-admin role with playlists.create.");
    const username = unique("collab");
    const password = "e2e collaborator passphrase";
    const displayName = `Sam ${username.slice(-5)}`;
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: displayName, roles: [role!.code] }, headers });
    expect(created.ok(), await created.text()).toBeTruthy();
    const collaborator = (await created.json()) as { id: string };

    const name = unique("E2E shared mix");
    const made = await page.request.post("/api/v1/playlists", { data: { name, track_ids: [tracks[0].id] }, headers });
    expect(made.ok()).toBeTruthy();
    const playlist = (await made.json()) as { id: string };
    const contextB = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
    const b = await contextB.newPage();

    try {
      // Owner: share with the second listener as a collaborator, through the Share dialog.
      await page.goto(`/playlists/${playlist.id}`);
      await page.getByTestId("playlist-share").click();
      const dialog = page.getByTestId("share-dialog");
      await expect(dialog.getByRole("radio", { name: /^Only you/ })).toBeChecked();
      await dialog.getByRole("combobox", { name: "Role for people you add" }).click();
      await page.getByRole("option", { name: "Can edit" }).click();
      await dialog.getByRole("searchbox", { name: "Add people" }).fill(username);
      await dialog.getByRole("button", { name: `Add ${displayName}` }).click();
      const member = dialog.getByTestId("share-member").filter({ hasText: displayName });
      await expect(member).toBeVisible();
      await expect(member.getByRole("combobox", { name: `What ${displayName} can do` })).toHaveText("Can edit");
      // Adding someone made the private playlist shared.
      await expect(dialog.getByRole("radio", { name: /^People you add/ })).toBeChecked();
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("playlist-badges")).toContainText("Collaborative");

      // Collaborator: the notification is waiting, and the playlist is under "Shared with you".
      await login(b, username, password);
      const bellB = b.getByTestId("notification-bell");
      await expect(bellB).toHaveAttribute("data-unread", "1");
      await expect(b.getByTestId("sidebar-playlists").getByTestId("sidebar-shared-heading")).toBeVisible();
      await expect(b.getByTestId("sidebar-playlists").getByTestId("sidebar-shared-playlist")).toContainText(name);
      await bellB.click();
      const invite = b.getByTestId("notification-panel").getByTestId("notification").filter({ hasText: name });
      await expect(invite).toContainText("invited you to collaborate");
      await invite.getByRole("button", { name: /^Unread: .*invited you to collaborate/ }).click();
      await expect(b).toHaveURL(new RegExp(`/playlists/${playlist.id}$`));
      await expect(bellB).toHaveAttribute("data-unread", "0");
      await expect(b.getByTestId("playlist-badges")).toContainText("Shared by");

      // They add a track from an album page.
      await b.goto(`/albums/${album!.id}`);
      const row = b.getByRole("list", { name: "Tracks" }).getByTestId("track-row").filter({ hasText: tracks[1].title }).first();
      const added = titleFromRowLabel(await row.getAttribute("aria-label"));
      await row.getByRole("button", { name: `More actions for ${added}` }).click();
      await b.getByRole("menuitem", { name: "Add to playlist" }).click();
      const saved = b.waitForResponse((r) => /\/playlists\/[^/]+\/tracks$/.test(r.url()) && r.request().method() === "POST");
      await b.getByRole("menuitem", { name }).click();
      expect((await saved).ok()).toBeTruthy();

      await b.goto(`/playlists/${playlist.id}`);
      await expect(b.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(2);
      // They can't remove the owner's track, but can remove their own.
      expect(await entryMenuItems(b, tracks[0].title)).not.toContain("Remove from playlist");
      expect(await entryMenuItems(b, added)).toContain("Remove from playlist");
      await rowFor(b, added).getByRole("button", { name: `More actions for ${added}` }).click();
      const removed = b.waitForResponse((r) => r.url().endsWith("/entries/remove") && r.request().method() === "POST");
      await b.getByRole("menuitem", { name: "Remove from playlist" }).click();
      expect((await removed).ok()).toBeTruthy();
      await expect(b.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(1);

      // Owner: the bell lights up live (Sonara Connect), and the activity tells the story.
      const bellA = page.getByTestId("notification-bell");
      await expect(bellA).not.toHaveAttribute("data-unread", "0", { timeout: 15_000 });
      await bellA.click();
      await expect(page.getByTestId("notification-panel").getByTestId("notification").filter({ hasText: `${displayName} added 1 track to` })).toBeVisible();
      await page.keyboard.press("Escape");
      await page.getByRole("tab", { name: "Activity" }).click();
      const activity = page.getByTestId("playlist-activity");
      await expect(activity).toContainText(`${displayName} added a track — ${added}`);
      await expect(activity).toContainText(`${displayName} removed a track — ${added}`);
      await expect(activity).toContainText(`You invited ${displayName} to collaborate`);

      // Owner makes it private again: the collaborator stays listed but loses access.
      await page.getByTestId("playlist-share").click();
      await dialog.getByRole("radio", { name: /^Only you/ }).click();
      await expect(dialog.getByTestId("general-access-note")).toContainText("stays on the list but can’t open the playlist");
      await expect(dialog.getByTestId("share-member").filter({ hasText: displayName })).toBeVisible();
      await page.keyboard.press("Escape");

      await b.reload();
      await expect(b.getByText("This playlist doesn’t exist or isn’t shared with you")).toBeVisible();
      await expect(b.getByTestId("sidebar-playlists")).not.toContainText(name);
    } finally {
      await contextB.close();
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
      await page.request.delete(`/api/v1/users/${collaborator.id}`, { headers });
      const mine = ((await (await page.request.get("/api/v1/notifications?limit=100")).json()) as { items: { id: string; data: { playlist_id?: string } }[] }).items;
      for (const n of mine.filter((x) => x.data?.playlist_id === playlist.id)) {
        await page.request.delete(`/api/v1/notifications/${n.id}`, { headers });
      }
    }
  });
});
