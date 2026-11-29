import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { DEMO_REASON, isDemoRestricted } from "./demo";

export const DEMO_TOAST_ID = "demo-restricted";

/**
 * The generic fallback for demo guests: a `403 demo_restricted` that no control labelled shows the server's message
 * in a toast. Mutations with an `onError` of their own show errors themselves and are left alone; callers that
 * catch the error usually toast the same message, so the toast waits a moment and skips an identical one.
 */
export function announceDemoRestricted(error: unknown, handledByCaller: boolean): void {
  if (handledByCaller || !isDemoRestricted(error)) return;
  const message = errorMessage(error, DEMO_REASON);
  window.setTimeout(() => {
    const shown = toast.getToasts().some((t) => "title" in t && t.title === message);
    if (!shown) toast.error(message, { id: DEMO_TOAST_ID });
  }, 0);
}
