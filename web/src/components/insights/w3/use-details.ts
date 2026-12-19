"use client";

/**
 * Sonara Insights (Phase 43): from a number to what's behind it, and choices a page keeps in its address, so a reload, a
 * shared link and the back button show the same.
 */
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import type { ChartPoint, ChartSelection } from "@/lib/insights/chart";
import { both } from "@/lib/insights/filters";
import type { FilterNode } from "@/lib/insights/types";
import { type DetailsHome, detailsHref, type DetailSetId } from "@/lib/insights/w3/details";

/** Changes some parts of the address and keeps the rest. */
export function useAddress() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const change = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params.toString());
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    const text = next.toString();
    router.replace(text ? `${pathname}?${text}` : pathname, { scroll: false });
  };
  return { params, change };
}

/** One of a few values, in the address under `name`; the first one is what a page starts with and isn't written down. */
export function useAddressChoice<T extends string>(name: string, values: readonly T[]): [T, (value: T) => void] {
  const { params, change } = useAddress();
  const asked = params.get(name) as T | null;
  const value = asked !== null && values.includes(asked) ? asked : values[0];
  return [value, (next) => change({ [name]: next === values[0] ? null : next })];
}

/** Where the numbers of a page lead. `base`: what its own question is filtered by already, which a row doesn't repeat. */
export function useDetails(home: DetailsHome) {
  const params = useSearchParams();
  const router = useRouter();
  const href = (of: DetailSetId, filter: unknown, options: { by?: string; all?: boolean } = {}) => detailsHref(of, filter, params, { home, ...options });
  return {
    href,
    /** For names in a list. */
    link: (of: DetailSetId, base: FilterNode | null = null) => (point: ChartPoint) => (point.drill ? href(of, both(base, point.drill as FilterNode)) : null),
    /** For marks of a chart. */
    open:
      (of: DetailSetId, base: FilterNode | null = null) =>
      ({ drill }: ChartSelection) => {
        const to = drill ? href(of, both(base, drill as FilterNode)) : null;
        if (to) router.push(to);
      },
  };
}
