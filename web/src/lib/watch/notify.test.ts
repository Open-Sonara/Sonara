import { beforeEach, describe, expect, it, vi } from "vitest";
import { calendarRange, moveFocus, shiftAnchor, timelineGroups } from "@/components/watch/notify/calendar";
import { groupByPeriod, upcomingFilters } from "@/components/watch/notify/upcoming";
import {
  addDays,
  bandLabel,
  dateLabel,
  dayHeading,
  expectedText,
  feedAddress,
  feedFilterText,
  isoDay,
  lastDayOfMonth,
  monthGrid,
  notifyApi,
  notifyKeys,
  offsetText,
  parseOffsets,
  reminderText,
  shiftMonth,
  stillToCome,
  todayIn,
  uncertainText,
  validClock,
  webcalAddress,
  weekStart,
} from "./notify";
import type { ReleaseSummary } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      // The settings group as it is on the server when a save reads it again.
      return Promise.resolve(method === "get" && path === "/settings/watch" ? { calendar_feeds_enabled: true, other_key: 3 } : {});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

function release(over: Partial<ReleaseSummary> = {}): ReleaseSummary {
  return {
    release_group_id: ID,
    title: "Night Drive",
    artist_name: "Nova Lines",
    artist_id: null,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2027-03-12",
    date_precision: "day",
    date_confidence: "official",
    release_timezone: null,
    lifecycle: "scheduled",
    lifecycle_changed_at: null,
    announced_at: null,
    released_at: null,
    checked_at: null,
    genres: [],
    album_id: null,
    artwork_url: null,
    followed: true,
    monitored: false,
    owned: false,
    ...over,
  };
}

describe("notify client", () => {
  it("calls the WN routes with their filters", async () => {
    await notifyApi.upcoming({ days: 365, artist_id: ID, primary_type: ["album", "ep"], confirmed: false });
    await notifyApi.calendar("2027-03-01", "2027-03-31", { followed: true, videos: true });
    await notifyApi.reminders({ release_group_id: ID });
    await notifyApi.remind(ID, [7, 0]);
    await notifyApi.remind(ID);
    await notifyApi.cancelReminder(ID);
    await notifyApi.releaseForAlbum(ID);
    await notifyApi.feeds();
    await notifyApi.createFeed("Mine", { followed_only: true });
    await notifyApi.revokeFeed(ID);
    await notifyApi.digest();
    await notifyApi.setDigest(null);
    await notifyApi.saveServerSettings({ max_calendar_feeds_per_user: 2 });
    expect(calls).toEqual([
      { method: "get", path: `/watch/upcoming?days=365&artist_id=${ID}&primary_type=album&primary_type=ep&confirmed=false`, body: undefined },
      { method: "get", path: "/watch/calendar?start=2027-03-01&end=2027-03-31&followed=true&videos=true", body: undefined },
      { method: "get", path: `/watch/reminders?release_group_id=${ID}`, body: undefined },
      { method: "post", path: "/watch/reminders", body: { release_group_id: ID, offsets: [7, 0] } },
      { method: "post", path: "/watch/reminders", body: { release_group_id: ID, offsets: null } },
      { method: "delete", path: `/watch/reminders/${ID}`, body: undefined },
      { method: "get", path: `/watch/releases?album_id=${ID}&limit=1`, body: undefined },
      { method: "get", path: "/watch/calendar-feeds", body: undefined },
      { method: "post", path: "/watch/calendar-feeds", body: { name: "Mine", filters: { followed_only: true } } },
      { method: "delete", path: `/watch/calendar-feeds/${ID}`, body: undefined },
      { method: "get", path: "/watch/digest", body: undefined },
      { method: "put", path: "/watch/digest", body: { frequency: null } },
      // The settings group is replaced whole: the save reads it again and merges the change into what's there now.
      { method: "get", path: "/settings/watch", body: undefined },
      { method: "put", path: "/settings/watch", body: { calendar_feeds_enabled: true, other_key: 3, max_calendar_feeds_per_user: 2 } },
    ]);
  });

  it("keeps its query keys under the watch roots the real-time resync refreshes", () => {
    expect(notifyKeys.upcoming({ days: 30 })).toEqual(["watch", "upcoming", { days: 30 }]);
    expect(notifyKeys.calendar("a", "b", {})).toEqual(["watch", "calendar", "a", "b", {}]);
    expect(notifyKeys.reminders()).toEqual(["watch", "reminders", {}]);
    expect(notifyKeys.feeds).toEqual(["watch", "calendar", "feeds"]);
    expect(notifyKeys.releaseForAlbum(ID)).toEqual(["watch", "releases", "album", ID]);
    expect(notifyKeys.digest[0]).toBe("watch");
    // The server's settings group shares one key with every other section of the Watch settings page.
    expect(notifyKeys.server).toEqual(["settings", "watch"]);
  });
});

describe("calendar dates", () => {
  it("does day arithmetic without time zones", () => {
    expect(isoDay(2027, 2, 29)).toBe("2027-03-01");
    expect(addDays("2027-12-31", 1)).toBe("2028-01-01");
    expect(addDays("2028-03-01", -1)).toBe("2028-02-29");
    expect(lastDayOfMonth(2028, 2)).toBe("2028-02-29");
    expect(lastDayOfMonth(2027, 12)).toBe("2027-12-31");
    expect(shiftMonth(2027, 1, -1)).toEqual({ year: 2026, month: 12 });
    expect(shiftMonth(2027, 12, 1)).toEqual({ year: 2028, month: 1 });
    // 12 March 2027 is a Friday.
    expect(weekStart("2027-03-12", "monday")).toBe("2027-03-08");
    expect(weekStart("2027-03-12", "sunday")).toBe("2027-03-07");
  });

  it("finds today in the person's time zone", () => {
    const now = new Date("2027-03-11T20:00:00Z");
    expect(todayIn("Pacific/Auckland", now)).toBe("2027-03-12");
    expect(todayIn("America/Los_Angeles", now)).toBe("2027-03-11");
    expect(todayIn(undefined, now)).toBe("2027-03-11");
    expect(todayIn("Not/AZone", now)).toBe("2027-03-11");
  });

  it("lays a month out as whole weeks from the week start", () => {
    const weeks = monthGrid(2027, 3, "monday");
    expect(weeks[0][0]).toBe("2027-03-01");
    expect(weeks.at(-1)?.[6]).toBe("2027-04-04");
    for (const w of weeks) expect(w).toHaveLength(7);
    expect(monthGrid(2027, 3, "sunday")[0][0]).toBe("2027-02-28");
  });

  it("writes dates at their precision, never a day that wasn't given", () => {
    expect(dateLabel("2027-03-12", "day")).toBe("12 March 2027");
    expect(dateLabel("2027-03", "month")).toBe("March 2027");
    expect(dateLabel("2027-03-01", "month")).toBe("March 2027");
    expect(dateLabel("2027", "year")).toBe("2027");
    expect(dateLabel(null)).toBe("Date not announced");
    expect(bandLabel("2027-05")).toBe("Sometime in May 2027");
    expect(bandLabel("2027")).toBe("Sometime in 2027");
    expect(dayHeading("2027-03-12")).toBe("Friday 12 March");
    expect(dayHeading("2027-03-12", true)).toBe("Friday 12 March 2027");
    expect(expectedText(release())).toBe("Expected 12 March 2027");
    expect(expectedText(release({ date: "2027-05", date_precision: "month" }))).toBe("Expected in May 2027");
    expect(expectedText(release({ date: null, date_precision: "unknown" }))).toBe("Date not announced");
  });

  it("says when a date isn't sure", () => {
    expect(uncertainText(release())).toBeNull();
    expect(uncertainText(release({ date_confidence: "conflicting" }))).toBe("Sources disagree on the date");
    expect(uncertainText(release({ lifecycle: "unconfirmed", date_confidence: null }))).toBe("Date not confirmed");
  });
});

describe("calendar views", () => {
  it("covers the right days for each view", () => {
    expect(calendarRange("month", "2027-03-12", "monday", "2027-03-01")).toEqual({ start: "2027-03-01", end: "2027-04-04", title: "March 2027" });
    expect(calendarRange("agenda", "2027-03-12", "monday", "2027-03-01")).toEqual({ start: "2027-03-01", end: "2027-03-31", title: "March 2027" });
    expect(calendarRange("week", "2027-03-12", "sunday", "2027-03-01")).toEqual({ start: "2027-03-07", end: "2027-03-13", title: "7 March 2027 – 13 March 2027" });
    expect(calendarRange("timeline", "2027-03-12", "monday", "2027-03-01")).toMatchObject({ start: "2027-03-01", end: "2028-02-29" });
    expect(calendarRange("recent", "2027-03-12", "monday", "2027-03-01")).toMatchObject({ start: "2027-01-30", end: "2027-03-01" });
  });

  it("moves Previous and Next by the view's unit", () => {
    expect(shiftAnchor("month", "2027-01-31", -1)).toBe("2026-12-01");
    expect(shiftAnchor("agenda", "2027-01-31", 1)).toBe("2027-02-01");
    expect(shiftAnchor("week", "2027-03-12", 1)).toBe("2027-03-19");
    expect(shiftAnchor("timeline", "2027-03-12", 1)).toBe("2027-03-12");
  });

  it("moves the grid's focus like a date picker", () => {
    expect(moveFocus("2027-03-12", "ArrowRight", "monday")).toBe("2027-03-13");
    expect(moveFocus("2027-03-01", "ArrowLeft", "monday")).toBe("2027-02-28");
    expect(moveFocus("2027-03-12", "ArrowDown", "monday")).toBe("2027-03-19");
    expect(moveFocus("2027-03-12", "ArrowUp", "monday")).toBe("2027-03-05");
    expect(moveFocus("2027-03-12", "Home", "monday")).toBe("2027-03-08");
    expect(moveFocus("2027-03-12", "End", "sunday")).toBe("2027-03-13");
    expect(moveFocus("2027-03-31", "PageDown", "monday")).toBe("2027-04-30");
    expect(moveFocus("2027-03-31", "PageUp", "monday")).toBe("2027-02-28");
    expect(moveFocus("2027-03-12", "a", "monday")).toBeNull();
  });

  it("puts a month's band after its days and a year's band after its months", () => {
    const day = (d: string) => ({ day: d, releases: [release()], videos: [], albums: [] });
    const groups = timelineGroups(
      [day("2027-05-03"), day("2027-04-20")],
      [
        { precision: "year", label: "2027", releases: [release()], albums: [] },
        { precision: "month", label: "2027-04", releases: [release()], albums: [] },
      ],
    );
    expect(groups.map((g) => [g.label, g.days.map((d) => d.day), g.bands.map((b) => b.label)])).toEqual([
      ["April 2027", ["2027-04-20"], ["2027-04"]],
      ["May 2027", ["2027-05-03"], []],
      ["Sometime in 2027", [], ["2027"]],
    ]);
  });

  it("groups the upcoming list by period and maps its filters", () => {
    const groups = groupByPeriod([release(), release({ date: "2027-03", date_precision: "month" }), release({ date: "2028", date_precision: "year" }), release({ date: null })]);
    expect(groups.map((g) => [g.label, g.items.length])).toEqual([
      ["March 2027", 2],
      ["2028", 1],
      ["Date not announced", 1],
    ]);
    expect(upcomingFilters("followed", "confirmed")).toEqual({ followed: true, monitored: undefined, confirmed: true });
    expect(upcomingFilters("all", "provisional")).toEqual({ followed: undefined, monitored: undefined, confirmed: false });
    expect(upcomingFilters("monitored", "all")).toEqual({ followed: undefined, monitored: true, confirmed: undefined });
  });
});

describe("reminders", () => {
  it("reads and writes offsets", () => {
    expect(offsetText(0)).toBe("On the day");
    expect(offsetText(1)).toBe("1 day before");
    expect(offsetText(7)).toBe("7 days before");
    expect(parseOffsets("0, 7 1")).toEqual([7, 1, 0]);
    expect(parseOffsets("7,7")).toEqual([7]);
    expect(parseOffsets("")).toBeNull();
    expect(parseOffsets("1,2,3,4,5,6")).toBeNull();
    expect(parseOffsets("366")).toBeNull();
    expect(parseOffsets("-1")).toBeNull();
    expect(parseOffsets("1.5")).toBeNull();
    expect(reminderText({ offset_days: 7, due_on: "2027-03-05" })).toBe("7 days before · 5 March 2027");
    expect(reminderText({ offset_days: 0, due_on: null })).toBe("On the day · when the day is announced");
  });

  it("knows which releases are still to come", () => {
    const today = "2027-03-12";
    expect(stillToCome(release(), today)).toBe(true);
    expect(stillToCome(release({ date: "2027-03-11" }), today)).toBe(false);
    expect(stillToCome(release({ lifecycle: "cancelled" }), today)).toBe(false);
    expect(stillToCome(release({ date: "2027-03", date_precision: "month" }), today)).toBe(true);
    expect(stillToCome(release({ date: "2027-03", date_precision: "month", lifecycle: "released" }), today)).toBe(false);
    expect(stillToCome(release({ date: "2027-02", date_precision: "month" }), today)).toBe(false);
    expect(stillToCome(release({ date: "2027", date_precision: "year" }), today)).toBe(true);
    expect(stillToCome(release({ date: null, lifecycle: "announced" }), today)).toBe(true);
    expect(stillToCome(release({ date: null, lifecycle: "released" }), today)).toBe(false);
  });

  it("checks quiet-hour times", () => {
    expect(validClock("22:00")).toBe(true);
    expect(validClock("07:30")).toBe(true);
    expect(validClock("24:00")).toBe(false);
    expect(validClock("7:30")).toBe(false);
  });
});

describe("calendar feeds", () => {
  it("builds the address to subscribe to", () => {
    expect(feedAddress("/api/v1/public/calendar/cal_abc.ics", "https://music.example")).toBe("https://music.example/api/v1/public/calendar/cal_abc.ics");
    expect(feedAddress("https://other.example/x.ics", "https://music.example")).toBe("https://other.example/x.ics");
    expect(webcalAddress("https://music.example/x.ics")).toBe("webcal://music.example/x.ics");
    expect(webcalAddress("http://music.example/x.ics")).toBe("webcal://music.example/x.ics");
  });

  it("describes a feed's filters", () => {
    expect(feedFilterText({})).toBe("All your releases");
    expect(feedFilterText({ followed_only: true, primary_types: ["album", "ep"] })).toBe("Only followed artists · Album, EP");
    expect(feedFilterText({ monitored_only: true, labels: ["Warp"] })).toBe("Only monitored · labels: Warp");
  });
});
