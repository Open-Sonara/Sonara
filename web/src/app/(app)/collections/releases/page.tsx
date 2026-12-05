import { redirect } from "next/navigation";

/** Monitored releases moved to the Watch center (Phase 37). */
export default function Page() {
  redirect("/watch/releases");
}
