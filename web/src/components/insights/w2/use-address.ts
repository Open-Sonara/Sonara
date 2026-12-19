"use client";

/** Sonara Insights (Phase 43), W2: choices of a page that live in its address beside the period, so links, reload and back keep them. */
import { usePathname, useRouter, useSearchParams } from "next/navigation";

export interface Address {
  get: (name: string) => string | null;
  all: (name: string) => string[];
  /** The value when it's one of these, else the first. */
  one: <T extends string>(name: string, values: readonly T[]) => T;
  /** null takes a part out. Replaces the entry, so "back" leaves the page. */
  set: (changes: Record<string, string | null>) => void;
  /** This page with changes, for a link. */
  href: (changes: Record<string, string | null>) => string;
}

export function useAddress(): Address {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const href: Address["href"] = (changes) => {
    const next = new URLSearchParams(params.toString());
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    const text = next.toString();
    return text ? `${pathname}?${text}` : pathname;
  };
  return {
    get: (name) => params.get(name),
    all: (name) => params.getAll(name),
    one: (name, values) => values.find((v) => v === params.get(name)) ?? values[0],
    set: (changes) => router.replace(href(changes), { scroll: false }),
    href,
  };
}

/** The page of a list (`?page=2`), counted from 1; anything else is the first. */
export function pageOf(address: Address): number {
  const n = Number(address.get("page"));
  return Number.isInteger(n) && n > 1 && n <= 10_000 ? n : 1;
}
