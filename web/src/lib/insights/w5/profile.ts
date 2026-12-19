/**
 * Sonara Insights (Phase 43, 58.41), W5: the public profile while somebody sets it up. Every statistic is off until they turn
 * it on, and has the page's time and delay unless it is given its own. Not desktop-synced; no `next/*` imports.
 */
import { periodText } from "../period";
import type { InsightsProfile, OutsidePeriod, ProfileConfig, ProfileStatistic, Visibility } from "./types";
import { delayText } from "./words";

export interface ProfileDraft {
  visibility: Visibility;
  config: ProfileConfig;
}

const OFF: ProfileStatistic = { on: false, limit: 5 };

export const draftOf = ({ visibility, config }: InsightsProfile): ProfileDraft => ({ visibility, config });

export const statisticOf = (config: ProfileConfig, key: string): ProfileStatistic => config.statistics[key] ?? OFF;

/** Changes one statistic; `undefined` for a time or a delay means: as on the page. */
export function withStatistic(config: ProfileConfig, key: string, changes: Partial<ProfileStatistic>): ProfileConfig {
  const { period, delay_days, ...rest } = { ...statisticOf(config, key), ...changes };
  const next: ProfileStatistic = { ...rest, ...(period ? { period } : {}), ...(typeof delay_days === "number" ? { delay_days } : {}) };
  return { ...config, statistics: { ...config.statistics, [key]: next } };
}

export const isOn = (config: ProfileConfig): boolean => Object.values(config.statistics).some((s) => s.on);

/** The same page, whatever order its parts were written in and with those that are off left out. */
function plain({ visibility, config }: ProfileDraft): string {
  const statistics = Object.entries(config.statistics)
    .filter(([, s]) => s.on)
    .sort(([a], [b]) => (a < b ? -1 : 1))
    .map(([key, s]) => [key, samePeriod(s.period), s.delay_days ?? null, s.limit]);
  return JSON.stringify([visibility, samePeriod(config.period), config.delay_days, config.include_imported, config.show_name, statistics]);
}

const samePeriod = (period: OutsidePeriod | null | undefined) => (!period ? null : "preset" in period ? period.preset : [period.from, period.to]);

export const sameProfile = (a: ProfileDraft, b: ProfileDraft): boolean => plain(a) === plain(b);

/** The kinds that are a ranking with a length to choose. */
export const hasLimit = (key: string): boolean => key === "top_artists" || key === "top_tracks";
/** Achievements have dates of their own, so no time to choose. */
export const hasPeriod = (key: string): boolean => key !== "achievements";

/** A statistic that is on, in a line: "Last 90 days, top 5, without the last day". */
export function statisticText(config: ProfileConfig, key: string): string {
  const one = statisticOf(config, key);
  return [hasPeriod(key) && periodText(one.period ?? config.period), hasLimit(key) && `top ${one.limit}`, delayText(one.delay_days ?? config.delay_days)].filter(Boolean).join(", ");
}
