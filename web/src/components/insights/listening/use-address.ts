"use client";

/**
 * Sonara Insights (Phase 43), W1: a choice of a page kept in its address (which heatmap, which steps), so it survives links,
 * reloading and going back. What the address has and the page doesn't know counts as not chosen.
 */
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";

/** Changes names of the address, and leaves the others; null or "" takes one out. */
export function useAddress(): { params: URLSearchParams; change: (changes: Record<string, string | null>, options?: { push?: boolean }) => void } {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const text = params.toString();
  const change = useCallback(
    (changes: Record<string, string | null>, { push = false }: { push?: boolean } = {}) => {
      const next = new URLSearchParams(text);
      for (const [name, value] of Object.entries(changes)) {
        if (value) next.set(name, value);
        else next.delete(name);
      }
      const search = next.toString();
      router[push ? "push" : "replace"](search ? `${pathname}?${search}` : pathname, { scroll: false });
    },
    [text, pathname, router],
  );
  return { params: new URLSearchParams(text), change };
}

export function useAddressChoice<T extends string>(name: string, allowed: readonly T[], otherwise: T): [T, (value: T) => void] {
  const { params, change } = useAddress();
  const text = params.get(name) as T | null;
  return [text !== null && allowed.includes(text) ? text : otherwise, (value) => change({ [name]: value === otherwise ? null : value })];
}
