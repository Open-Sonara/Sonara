import { beforeEach, describe, expect, it, vi } from "vitest";
import { actionLabel, bytesText, deferredText, durationText, lengthText, MISSING_STATUSES, missingApi, missingKeys, moneyText, rowActions, STATUS_FILTERS, STATUS_LABELS } from "./missing";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, body?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : body });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

describe("missing recordings client", () => {
  it("calls the documented endpoints", async () => {
    await missingApi.list({ status: "open", sort: "priority", collection_id: ID, q: "", cursor: null });
    await missingApi.counts(ID);
    await missingApi.get(ID);
    await missingApi.act(ID, "acquire");
    await missingApi.bulk([ID], "ignore");
    await missingApi.setPriority(ID, 40);
    await missingApi.history({ limit: 10 });
    await missingApi.review({ kind: "approval" });
    await missingApi.reviewCounts();
    await missingApi.preview(ID);
    await missingApi.confirm(ID);
    await missingApi.complete(ID, { preview_job_id: ID });
    expect(calls).toEqual([
      { method: "get", path: `/library/missing-recordings?status=open&sort=priority&collection_id=${ID}` },
      { method: "get", path: `/library/missing-recordings/counts?collection_id=${ID}` },
      { method: "get", path: `/library/missing-recordings/${ID}` },
      { method: "post", path: `/library/missing-recordings/${ID}/acquire`, body: undefined },
      { method: "post", path: "/library/missing-recordings/actions", body: { ids: [ID], action: "ignore" } },
      { method: "patch", path: `/library/missing-recordings/${ID}`, body: { priority_override: 40 } },
      { method: "get", path: "/library/missing-recordings/history?limit=10" },
      { method: "get", path: "/collections/review?kind=approval" },
      { method: "get", path: "/collections/review/counts" },
      { method: "post", path: `/collections/${ID}/preview`, body: { include_replication: true } },
      { method: "post", path: `/collection-jobs/${ID}/confirm`, body: undefined },
      { method: "post", path: `/collections/${ID}/complete`, body: { preview_job_id: ID } },
    ]);
  });

  it("keys everything under the collections prefix", () => {
    expect(missingKeys.list({ status: "open" })[0]).toBe("collections");
    expect(missingKeys.reviewCounts[0]).toBe("collections");
  });
});

describe("missing recording words", () => {
  it("labels every status", () => {
    expect(Object.keys(STATUS_LABELS).sort()).toEqual([...MISSING_STATUSES].sort());
    expect(MISSING_STATUSES).toHaveLength(16);
    expect(STATUS_LABELS.completed).toEqual({ label: "In your library", tone: "good" });
    expect(STATUS_FILTERS[0]).toEqual({ value: "open", label: "Still missing" });
  });

  it("offers what a person may do", () => {
    const all = { acquire: true, approveDownloads: true };
    expect(rowActions({ status: "missing" }, all)).toEqual(["acquire", "search", "ignore"]);
    expect(rowActions({ status: "missing" }, { acquire: false, approveDownloads: false })).toEqual(["wishlist", "search", "ignore"]);
    expect(rowActions({ status: "review" }, all)).toEqual(["approve", "reject", "ignore"]);
    expect(rowActions({ status: "awaiting_approval" }, { acquire: true, approveDownloads: false })).toEqual(["ignore"]);
    expect(rowActions({ status: "awaiting_approval" }, all)).toEqual(["approve", "reject", "ignore"]);
    expect(rowActions({ status: "ignored" }, all)).toEqual(["restore"]);
    expect(rowActions({ status: "completed" }, all)).toEqual([]);
    expect(actionLabel("acquire", false)).toBe("Add to wishlist");
    expect(actionLabel("acquire", true)).toBe("Request");
  });

  it("says why something waits and formats estimates", () => {
    expect(deferredText(null, null)).toBeNull();
    expect(deferredText("daily_acquisitions", null)).toBe("Waiting for today’s limit of automatic acquisitions");
    expect(deferredText("brand_new", "2026-12-05T10:00:00Z")).toMatch(/^Waiting for brand new until Dec 5, 2026/);
    expect(bytesText(0)).toBe("0 bytes");
    expect(bytesText(1_500_000)).toBe("1.5 MB");
    expect(bytesText(250_000_000_000)).toBe("250 GB");
    expect(bytesText(null)).toBe("Unknown");
    expect(durationText(30)).toBe("about 30 seconds");
    expect(durationText(1800)).toBe("about 30 minutes");
    expect(durationText(7200)).toBe("about 2 hours");
    expect(durationText(null)).toBeNull();
    expect(moneyText(1.234, "USD")).toBe("$1.23");
    expect(moneyText(2, null)).toBe("2.00");
    expect(lengthText(200_000)).toBe("3:20");
  });
});
