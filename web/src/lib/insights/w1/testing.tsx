/** For W1's component tests: a page as the center's shell holds it (a query client, and the drawer that explains numbers). */
import type { ReactNode } from "react";
import { MethodologyProvider } from "@/components/insights/methodology";
import { renderWithQueries } from "../w4/testing";

export { expectAccessible, refusal } from "../w4/testing";

export function renderPage(node: ReactNode) {
  const shell = (child: ReactNode) => <MethodologyProvider>{child}</MethodologyProvider>;
  const view = renderWithQueries(shell(node));
  return { ...view, rerender: (next: ReactNode) => view.rerender(shell(next)) };
}
