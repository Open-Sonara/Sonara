/**
 * For the tests of Insights' cards and sharing (Phase 43, W5): a server that answers by method and path, so the real calls,
 * their keys and what they send are tested along. What isn't listed is a 404, like something that isn't there.
 */
import { createRequire } from "node:module";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { onTestFinished, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { insightsStatus } from "@/lib/insights/fixtures";
import { insightsKeys } from "@/lib/insights/keys";
import { keepAnswers, MemoryAnswerStore } from "@/lib/insights/w1/offline";

export interface Call {
  method: string;
  path: string;
  query: URLSearchParams;
  body: unknown;
  headers: Headers;
}

/** An answer, an `ApiError`, a `Blob`, or a function of the call that gives one of them. */
export type Routes = Record<string, unknown>;

export function serve(routes: Routes = {}) {
  const calls: Call[] = [];
  const all: Routes = { "GET /insights/status": insightsStatus(), ...routes };
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://localhost");
    const call: Call = { method: init.method ?? "GET", path: url.pathname.replace(/^\/api\/v1/, ""), query: url.searchParams, body: init.body ? JSON.parse(String(init.body)) : undefined, headers: new Headers(init.headers) };
    calls.push(call);
    const found = all[`${call.method} ${call.path}`];
    let answer = typeof found === "function" ? await (found as (call: Call) => unknown)(call) : found;
    if (found === undefined) answer = new ApiError({ status: 404, code: "not_found", message: `No ${call.method} ${call.path}` });
    if (answer instanceof ApiError) return new Response(JSON.stringify({ error: { code: answer.code, message: answer.message, details: answer.details, request_id: "r" } }), { status: answer.status, headers: { "Content-Type": "application/json" } });
    if (answer instanceof Response) return answer;
    if (answer instanceof Blob) return new Response(await answer.text(), { headers: { "Content-Type": answer.type } });
    return answer === undefined || answer === null ? new Response(answer === null ? "null" : null, { status: answer === null ? 200 : 204, headers: { "Content-Type": "application/json" } }) : new Response(JSON.stringify(answer), { headers: { "Content-Type": "application/json" } });
  });
  return {
    calls,
    /** Changes what the next calls get. */
    now: (changes: Routes) => void Object.assign(all, changes),
    made: (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path),
  };
}

export function show(element: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retryDelay: 0, refetchOnWindowFocus: false } } });
  return { client, ...render(<QueryClientProvider client={client}>{element}</QueryClientProvider>) };
}

/** This browser kept a number for reading without a connection. The answer: whether it's still there. */
export async function keptOffline(client: QueryClient): Promise<() => boolean> {
  const store = new MemoryAnswerStore();
  const key = [...insightsKeys.numbers, "from before"];
  const id = JSON.stringify(key);
  await store.put([{ id, owner: "me", key, at: 1, data: { plays: 3 } }], 80);
  const keeping = keepAnswers(client, "me", store);
  onTestFinished(() => keeping.stop());
  await keeping.ready;
  return () => store.answers.has(id);
}

/** jsdom has no addresses for files in memory. */
export function stubObjectUrls() {
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:card-${++n}`);
  URL.revokeObjectURL = vi.fn();
}

/** axe as the e2e suite has it (a dependency of @axe-core/playwright): the same rules, minus what needs a layout. */
const axe = createRequire(createRequire(import.meta.url).resolve("@axe-core/playwright"))("axe-core") as { run: (node: Element, options: object) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }> };

export async function violations(node: Element = document.body): Promise<string[]> {
  const found = await axe.run(node, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"], rules: { "color-contrast": { enabled: false }, "target-size": { enabled: false } } });
  return found.violations.map((v) => `${v.id}: ${v.nodes[0]?.html.slice(0, 160)}`);
}

/** What Radix' select needs of a browser. */
export function stubSelect() {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.setPointerCapture ??= () => undefined;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
}
