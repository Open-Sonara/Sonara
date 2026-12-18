import { describe, expect, it } from "vitest";
import { DESTINATION_ROUTES, MOBILE_TABS } from "@/lib/workspace/workspace";
import { statisticsPlace } from "./use-place";

describe("the place of Statistics in the menus", () => {
  it("is Insights' while it's on, and Statistics' otherwise", () => {
    expect(statisticsPlace(true)).toEqual({ label: "Insights", href: "/insights" });
    expect(statisticsPlace(false)).toEqual({ label: "Statistics", href: "/stats" });
    expect(statisticsPlace(undefined)).toEqual({ label: "Statistics", href: "/stats" }); // an older server
    expect(statisticsPlace(undefined, false)).toEqual({ label: "Insights", href: "/insights" }); // not known yet
  });

  it("is what its destination and its phone tab say", () => {
    expect(DESTINATION_ROUTES.statistics).toBe("/insights");
    expect(MOBILE_TABS.statistics).toEqual(statisticsPlace(true));
  });
});
