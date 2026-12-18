/** For W4's component tests: a query client around a component, and axe as the e2e suite has it. Only tests import it. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createRequire } from "node:module";
import type { ReactNode } from "react";
import { expect } from "vitest";
import { ApiError } from "@/lib/api/errors";

const axe = createRequire(createRequire(import.meta.url).resolve("@axe-core/playwright"))("axe-core") as {
  run: (node: Element, options: object) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }>;
};

// jsdom has no pointer capture and no scrolling, which Radix' select asks for.
Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.releasePointerCapture ??= () => undefined;
Element.prototype.scrollIntoView ??= () => undefined;

/** The rules that can be judged without a layout. */
export async function expectAccessible(node: Element = document.body): Promise<void> {
  const found = await axe.run(node, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"], rules: { "color-contrast": { enabled: false }, "target-size": { enabled: false } } });
  expect(found.violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}

export function renderWithQueries(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0, gcTime: Infinity } } });
  const around = (child: ReactNode) => <QueryClientProvider client={client}>{child}</QueryClientProvider>;
  const view = render(around(node));
  return { client, ...view, rerender: (next: ReactNode) => view.rerender(around(next)) };
}

export const refusal = (status: number, code: string, details: Record<string, unknown> = {}, message = "No.") => new ApiError({ status, code, message, details });
