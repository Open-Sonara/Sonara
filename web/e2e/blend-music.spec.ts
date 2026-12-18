import { randomUUID } from "node:crypto";
import { deflateSync } from "node:zlib";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 42 (Sonara Blend), W2: the music of a Blend. Two new people with a few plays each make a Blend; its playlist says
 * why each track is there; one is played and liked, one vetoed, one pinned; a new playlist keeps the pin and leaves the
 * veto out; a track added from the search is removed again, suggested by the other person and approved under Votes and
 * suggestions; the tracks people added are reordered with the keyboard; the playlist is kept in the person's playlists;
 * a discovery goes into a collection; and a picture becomes the cover. Every page passes axe. The two accounts (and so
 * everything they made) are deleted at the end, and the server's cooldown for new playlists is put back as it was. Works
 * with CI's library of five tracks: the Blend plays only music someone in it knows, so the two tracks nobody played stay
 * out of its playlists and can be added by hand.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

// a control that isn't there fails in seconds, not at the end of the long test timeout
test.use({ actionTimeout: 15_000 });

interface Track {
  id: string;
  title: string;
  duration_ms: number;
}

interface Item {
  key: string;
  section: string;
  pinned: boolean;
  playable: boolean;
  track: { title: string } | null;
  reason: { text: string } | null;
}

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector = "[data-testid=blend-shell]") {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** A small valid PNG in one color (a new color each run, so the picture is never in the library already). */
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
  ihdr[8] = 8;
  ihdr[9] = 2;
  const color = [Math.floor(Math.random() * 256), Math.floor(Math.random() * 256), Math.floor(Math.random() * 256)];
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(size * 3, 0)]);
  for (let x = 0; x < size; x++) row.set(color, 1 + x * 3);
  const raw = Buffer.concat(Array.from({ length: size }, () => row));
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", ihdr), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

async function playlistOf(request: APIRequestContext, id: string): Promise<{ snapshot: { number: number } | null; items: Item[] }> {
  const response = await request.get(`/api/v1/blends/${id}/tracks`);
  expect(response.ok(), await response.text()).toBeTruthy();
  return (await response.json()) as { snapshot: { number: number } | null; items: Item[] };
}

/** Plays that count, a few minutes apart, within the last hours. */
async function seedPlays(page: Page, tracks: Track[], times: number[]) {
  const headers = await headersFor(page);
  let offset = 0;
  for (const [i, track] of tracks.entries()) {
    for (let n = 0; n < times[i]; n++) {
      offset += 5;
      const played = await page.request.post("/api/v1/playback/events", {
        data: { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(Date.now() - (240 - offset) * 60_000).toISOString(), played_ms: track.duration_ms, final: true },
        headers,
      });
      expect(played.ok(), await played.text()).toBeTruthy();
    }
  }
}

test("a Blend's music: reasons, votes, pins, suggestions, reordering, keeping, discoveries and the cover", async ({ page, browser, baseURL }) => {
  test.setTimeout(600_000); // two playlists are made, and deleting two accounts may wait for a backup
  await login(page);
  const admin = await headersFor(page);
  test.skip((await waitForLibrary(page.request, 4)) < 4, "Needs a library of four tracks or more. Set E2E_LIBRARY_PATH when running the setup project.");
  const library = ((await (await page.request.get("/api/v1/tracks?sort=title&limit=100")).json()) as { items: Track[] }).items;
  const name = unique("Road trip music");
  const password = "e2e blend music passphrase";
  const people: { id: string; username: string }[] = [];
  for (const who of ["Ana", "Ben"]) {
    const username = unique(`blend-${who.toLowerCase()}`);
    const made = await page.request.post("/api/v1/users", { data: { username, display_name: who, password, roles: ["user"] }, headers: admin });
    expect(made.ok(), await made.text()).toBeTruthy();
    people.push({ id: ((await made.json()) as { id: string }).id, username });
  }
  const before = (await (await page.request.get("/api/v1/settings/blend")).json()) as Record<string, unknown> & { manual_cooldown_minutes: number };
  const ana = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
  const ben = await browser.newContext({ baseURL });
  try {
    // two new playlists in a row: no wait between them while the spec runs
    const quick = await page.request.put("/api/v1/settings/blend", { data: { ...before, manual_cooldown_minutes: 0 }, headers: admin });
    expect(quick.ok(), await quick.text()).toBeTruthy();

    const a = await ana.newPage();
    const b = await ben.newPage();
    await login(a, people[0].username, password);
    await login(b, people[1].username, password);
    await seedPlays(a, library.slice(0, 3), [4, 3, 2]);
    await seedPlays(b, library.slice(0, 3), [2, 3, 4]);

    // Ana makes the Blend (one veto takes a track out) and invites Ben, who joins with what the Blend suggests
    const ha = await headersFor(a);
    const hb = await headersFor(b);
    const options = (await (await a.request.get("/api/v1/blends/options")).json()) as { switches: { id: string; default: boolean }[] };
    const choices = { sharing: Object.fromEntries(options.switches.map((s) => [s.id, s.default])), anonymous: false };
    const made = await a.request.post("/api/v1/blends", {
      data: { name, type: "group", choices, settings: { voting: { enabled: true, rule: "any", applies_to: "everything" }, rules: { allow_unfamiliar: false } } },
      headers: ha,
    });
    expect(made.ok(), await made.text()).toBeTruthy();
    const id = ((await made.json()) as { id: string }).id;
    const invited = await a.request.post(`/api/v1/blends/${id}/invitations`, { data: { user_id: people[1].id }, headers: ha });
    expect(invited.ok(), await invited.text()).toBeTruthy();
    const { consent } = (await (await b.request.get(`/api/v1/blends/${id}/consent`)).json()) as { consent: { consent_version: number; suggested: Record<string, unknown> } };
    const joined = await b.request.post(`/api/v1/blends/${id}/join`, { data: { consent_version: consent.consent_version, choices: consent.suggested }, headers: hb });
    expect(joined.ok(), await joined.text()).toBeTruthy();
    const generated = (items: Item[]) => items.filter((i) => i.section === "generated" && i.playable && i.track);
    await expect.poll(async () => generated((await playlistOf(a.request, id)).items).length, { timeout: 180_000, intervals: [2000] }).toBeGreaterThanOrEqual(3);

    // the playlist says why each track is there
    const first = await playlistOf(a.request, id);
    const made1 = generated(first.items);
    await a.goto(`/blends/${id}/playlist`);
    const tracks = a.getByTestId("blend-made-tracks");
    await expect(tracks.getByTestId("track-row").first()).toBeVisible();
    if (made1[0].reason?.text) await expect(tracks).toContainText(made1[0].reason.text);
    await a.getByRole("button", { name: "Why these tracks?" }).click();
    await expect(a.getByTestId("blend-why")).toContainText("Mode");
    await axe(a);

    // play one and like it
    const liked = made1[0];
    const likedRow = tracks.getByTestId("track-row").filter({ hasText: liked.track!.title }).first();
    await likedRow.hover(); // a row's Play button shows on hover or keyboard focus
    await likedRow.getByRole("button", { name: `Play ${liked.track!.title}` }).click();
    await expect(a.getByTestId("player-bar").getByTestId("now-playing")).toContainText(liked.track!.title, { timeout: 20_000 });
    await a.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click().catch(() => undefined);
    const vote = likedRow.getByRole("group", { name: `Your vote on ${liked.track!.title}` });
    await vote.getByRole("button", { name: "Like", exact: true }).click();
    await expect(vote.getByRole("button", { name: "Like", exact: true })).toHaveAttribute("aria-pressed", "true");

    // veto another: it leaves the playlist at once
    const vetoed = made1[1];
    const vetoRow = tracks.getByTestId("track-row").filter({ hasText: vetoed.track!.title }).first();
    await vetoRow.getByRole("group", { name: `Your vote on ${vetoed.track!.title}` }).getByRole("button", { name: "Veto…" }).click();
    const say = a.getByRole("dialog", { name: "Your say about this track" });
    await expect(say.getByRole("checkbox", { name: "Veto it" })).toBeChecked();
    await say.getByRole("button", { name: "Save" }).click();
    await expect.poll(async () => (await playlistOf(a.request, id)).items.some((i) => i.key === vetoed.key), { timeout: 30_000 }).toBe(false);

    // pin a third from its menu
    const pinned = made1[2];
    const pinRow = tracks.getByTestId("track-row").filter({ hasText: pinned.track!.title }).first();
    await pinRow.getByRole("button", { name: `More actions for ${pinned.track!.title}` }).click();
    await a.getByRole("menuitem", { name: "Pin", exact: true }).click();
    await expect(a.getByText(`Pinned: “${pinned.track!.title}`)).toBeVisible();

    // a new playlist keeps the pin and leaves the veto out
    await a.getByTestId("blend-refresh").click();
    await expect.poll(async () => (await playlistOf(a.request, id)).snapshot?.number ?? 0, { timeout: 180_000, intervals: [2000] }).toBeGreaterThan(first.snapshot?.number ?? 0);
    const second = await playlistOf(a.request, id);
    expect(second.items.find((i) => i.key === pinned.key)?.pinned).toBe(true);
    expect(second.items.some((i) => i.key === vetoed.key)).toBe(false);
    await a.reload();
    await expect(a.getByTestId("blend-made-tracks")).toContainText(pinned.track!.title);

    // Ana adds a track by hand from the search, then removes it again: it leaves the playlist
    const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const addByHand = async (title: string) => {
      await a.getByTestId("blend-add-tracks").click();
      const adding = a.getByRole("dialog", { name: "Add tracks" });
      await adding.getByRole("searchbox", { name: "Search the library" }).fill(title);
      await adding.getByRole("button", { name: new RegExp(`^Add ${escape(title)} by`) }).first().click();
      await expect(a.getByText(`“${title}” is in the playlist.`)).toBeVisible();
      await a.keyboard.press("Escape");
    };
    const inPlaylist = new Set(second.items.map((i) => i.key));
    const outside = library.map((t) => ({ key: `t:${t.id}`, title: t.title })).filter((t) => !inPlaylist.has(t.key) && t.key !== vetoed.key);
    expect(outside.length, "two tracks of the library that nobody played, so they aren't in the playlist").toBeGreaterThanOrEqual(2);
    const [suggestedItem, handItem] = outside;
    const suggested = suggestedItem.title;
    const byHand = handItem.title;
    await addByHand(suggested);
    const added = a.getByTestId("blend-added-tracks").getByTestId("track-row");
    await expect(added).toHaveCount(1);
    await added.first().getByRole("button", { name: `More actions for ${suggested}` }).click();
    await a.getByRole("menuitem", { name: "Remove from the playlist" }).click();
    await a.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await expect(a.getByTestId("blend-playlist-live")).toContainText(`Removed ${suggested}`);
    await expect.poll(async () => (await playlistOf(a.request, id)).items.some((i) => i.key === suggestedItem.key)).toBe(false);

    // Ben suggests it; Ana approves it under Votes and suggestions
    const sent = await b.request.post(`/api/v1/blends/${id}/suggestions`, { data: { recording_key: suggestedItem.key, note: "For the long straight bits" }, headers: hb });
    expect(sent.ok(), await sent.text()).toBeTruthy();
    await a.goto(`/blends/${id}/votes`);
    const card = a.getByTestId("blend-suggestion").filter({ hasText: suggested });
    await expect(card).toContainText("For the long straight bits");
    await axe(a);
    await card.getByRole("button", { name: "Approve" }).click();
    await expect(a.getByText("Approved: it’s in the playlist.")).toBeVisible();

    // Ana adds another, then moves the suggested one down with the keyboard
    await a.goto(`/blends/${id}/playlist`);
    await expect(added.first()).toContainText(suggested);
    await addByHand(byHand);
    await expect(added).toHaveCount(2);
    await expect(added.first()).toContainText(suggested);
    await added.first().focus();
    await a.keyboard.press("Alt+ArrowDown");
    await expect(a.getByTestId("blend-playlist-live")).toContainText("moved to place 2 of 2.");
    await expect
      .poll(async () => ((await (await a.request.get(`/api/v1/blends/${id}/curated`)).json()) as { added: { key: string }[] }).added.map((i) => i.key))
      .toEqual([handItem.key, suggestedItem.key]);
    await axe(a);

    // kept in Ana's playlists
    await a.getByTestId("blend-keep-switch").click();
    await expect(a.getByTestId("blend-keep-switch")).toHaveAttribute("aria-checked", "true");
    await a.goto("/playlists");
    await expect(a.getByTestId("playlist-card").filter({ hasText: name })).toBeVisible();

    // a discovery into a new collection of Ana's
    await a.goto(`/blends/${id}/discoveries`);
    await expect(a.getByTestId("blend-discoveries")).toBeVisible();
    await axe(a);
    const discoveries = await a.request.get(`/api/v1/blends/${id}/discoveries`);
    const found = ((await discoveries.json()) as { items: { id: string }[] }).items;
    if (found.length === 0) {
      test.info().annotations.push({ type: "skipped step", description: "No discovery was found in this library, so none went into a collection." });
    } else {
      const discovery = a.getByTestId("blend-discovery").first();
      await discovery.getByRole("button", { name: "Add to a collection" }).click();
      const save = a.getByRole("dialog", { name: "Save to my collections" });
      await save.getByLabel("Name").fill(`${name} finds`);
      await save.getByRole("button", { name: "Save" }).click();
      await expect(a.getByText(`Saved to “${name} finds”.`)).toBeVisible();
    }
    await a.goto(`/blends/${id}/collections`);
    await expect(a.getByTestId("blend-watchlist")).toBeVisible();
    await axe(a);

    // a picture as the cover
    await a.goto(`/blends/${id}/settings`);
    const cover = a.getByTestId("blend-artwork");
    await cover.getByRole("radio", { name: "A picture" }).click();
    await cover.getByTestId("blend-artwork-file").setInputFiles({ name: "cover.png", mimeType: "image/png", buffer: png() });
    await cover.getByRole("button", { name: "Upload" }).click();
    await expect(cover).toContainText("A picture someone uploaded.");
    await axe(a);
    const art = (await (await a.request.get(`/api/v1/blends/${id}/artwork`)).json()) as { mode: string; artwork_url: string | null };
    expect(art.mode).toBe("uploaded");
    expect(art.artwork_url).toBeTruthy();

    const gone = await a.request.delete(`/api/v1/blends/${id}`, { headers: ha });
    expect(gone.ok(), await gone.text()).toBeTruthy();
  } finally {
    await ana.close();
    await ben.close();
    await page.request.put("/api/v1/settings/blend", { data: before, headers: admin });
    for (const person of people) await deleteUserAccount(page.request, person.id, admin);
  }
});
