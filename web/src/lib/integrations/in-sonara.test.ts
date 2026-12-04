import { describe, expect, it } from "vitest";
import type { InSonara } from "@/lib/api/types";
import { inSonaraLink, listedPlaylists } from "./in-sonara";

const value = (status: InSonara["status"], ids: Partial<InSonara>): InSonara => ({
  status,
  name: "Road trip",
  playlist_id: null,
  import_id: null,
  subscription_id: null,
  ...ids,
});

describe("inSonaraLink", () => {
  it("links imported and monitored playlists to the Sonara playlist", () => {
    expect(inSonaraLink(value("imported", { playlist_id: "p1", import_id: "i1" }))).toEqual({ prefix: "Imported as", href: "/playlists/p1" });
    expect(inSonaraLink(value("monitored", { playlist_id: "p2", subscription_id: "s1" }))).toEqual({ prefix: "Monitored as", href: "/playlists/p2" });
  });

  it("links to the import or the subscription while there is no playlist", () => {
    expect(inSonaraLink(value("importing", { import_id: "i2" }))).toEqual({ prefix: "Import not finished:", href: "/imports/i2" });
    expect(inSonaraLink(value("monitored", { subscription_id: "s2" }))).toEqual({ prefix: "Monitored as", href: "/subscriptions/s2" });
  });
});

describe("listedPlaylists", () => {
  const items = [{ id: "a", in_sonara: value("imported", { playlist_id: "p" }) }, { id: "b", in_sonara: null }, { id: "c" }];

  it("hides playlists already in Sonara unless shown, and counts them", () => {
    expect(listedPlaylists(items, false)).toEqual({ shown: [items[1], items[2]], imported: 1 });
    expect(listedPlaylists(items, true)).toEqual({ shown: items, imported: 1 });
  });
});
