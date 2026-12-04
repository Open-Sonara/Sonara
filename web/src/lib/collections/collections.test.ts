import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Permission } from "@/lib/api/types";
import { collectionKeys, collectionQuery, collectionsApi } from "./api";
import { canEditCollection, canManageCollection, canManageCollections, canUseCollections, completionText, countsText, CREATABLE_KINDS, kindLabel } from "./labels";
import { activeCollectionSection, COLLECTION_SECTIONS } from "./nav";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

describe("collections client", () => {
  it("builds list queries without empty values", () => {
    expect(collectionQuery({ scope: "mine", state: "current", q: "", cursor: null, limit: 50 })).toBe("?scope=mine&state=current&limit=50");
    expect(collectionQuery({})).toBe("");
  });

  it("calls the documented endpoints", async () => {
    const id = "0193a2b4-0000-7000-8000-000000000001";
    await collectionsApi.list({ scope: "system", q: "jazz & blues" });
    await collectionsApi.create({ kind: "custom", name: "Mine" });
    await collectionsApi.update(id, { name: "New" });
    await collectionsApi.archive(id);
    await collectionsApi.restore(id);
    await collectionsApi.pause(id);
    await collectionsApi.resume(id);
    await collectionsApi.remove(id);
    await collectionsApi.cancelJob(id);
    expect(calls).toEqual([
      { method: "get", path: "/collections?scope=system&q=jazz+%26+blues" },
      { method: "post", path: "/collections", body: { kind: "custom", name: "Mine" } },
      { method: "patch", path: `/collections/${id}`, body: { name: "New" } },
      { method: "post", path: `/collections/${id}/archive`, body: undefined },
      { method: "post", path: `/collections/${id}/restore`, body: undefined },
      { method: "post", path: `/collections/${id}/pause`, body: undefined },
      { method: "post", path: `/collections/${id}/resume`, body: undefined },
      { method: "delete", path: `/collections/${id}` },
      { method: "post", path: `/collection-jobs/${id}/cancel`, body: undefined },
    ]);
  });

  it("keys lists under one prefix so a change refreshes every list", () => {
    expect(collectionKeys.list({ scope: "mine" }).slice(0, 2)).toEqual([...collectionKeys.lists]);
    expect(collectionKeys.detail("x")[0]).toBe(collectionKeys.all[0]);
  });
});

describe("collection words", () => {
  it("never shows 100 % for a collection without eligible requirements", () => {
    expect(completionText({ completion: null, provisional: false })).toBe("Not applicable");
    expect(completionText({ completion: 86.67, provisional: false })).toBe("86.67 %");
    expect(completionText({ completion: 50, provisional: true })).toBe("50 % (provisional)");
    expect(completionText({ completion: 12.5, provisional: false })).toBe("12.5 %");
    expect(countsText({ eligible: 0, satisfied: 0 })).toBe("No requirements yet");
    expect(countsText({ eligible: 1500, satisfied: 13 })).toBe("13 of 1,500 recordings");
  });

  it("names kinds, including module kinds", () => {
    expect(kindLabel("artist")).toBe("Artist discography");
    expect(kindLabel("module:io.example:set")).toBe("From a module");
    expect(kindLabel("brand_new")).toBe("Brand new");
    expect(CREATABLE_KINDS).toEqual(["recording_set", "custom"]);
  });

  it("follows the access levels", () => {
    expect([canEditCollection("owner"), canEditCollection("edit"), canEditCollection("view")]).toEqual([true, true, false]);
    expect([canManageCollection("manage"), canManageCollection("edit")]).toEqual([true, false]);
    const who = (...permissions: Permission[]) => ({ permissions });
    expect(canUseCollections(who("collections.use"))).toBe(true);
    expect(canUseCollections(who("library.view"))).toBe(false);
    expect(canManageCollections(who("collections.use"))).toBe(false);
    expect(canManageCollections(who("collections.manage"))).toBe(true);
  });
});

describe("collections sections", () => {
  it("puts a collection's own page under My collections", () => {
    expect(activeCollectionSection("/collections/mine")).toBe("/collections/mine");
    expect(activeCollectionSection("/collections/0193a2b4-0000-7000-8000-000000000001")).toBe("/collections/mine");
    expect(activeCollectionSection("/collections/somewhere-else")).toBeNull();
    expect(COLLECTION_SECTIONS.map((s) => s.label)).toEqual(["Overview", "My collections", "Missing originals", "Missing videos"]);
  });

  it("marks the overview only on /collections itself", () => {
    expect(activeCollectionSection("/collections")).toBe("/collections");
    expect(activeCollectionSection("/collections/videos")).toBe("/collections/videos");
    expect(activeCollectionSection("/collections", [{ href: "/collections/mine", label: "Mine" }])).toBeNull();
  });

  it("matches the longest section that a path starts with", () => {
    const sections = [{ href: "/collections/missing", label: "Missing" }, { href: "/collections/missing-videos", label: "Videos" }];
    expect(activeCollectionSection("/collections/missing-videos/x", sections)).toBe("/collections/missing-videos");
    expect(activeCollectionSection("/collections/missing", sections)).toBe("/collections/missing");
  });
});
