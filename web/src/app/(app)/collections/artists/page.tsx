import { redirect } from "next/navigation";

/** Monitored artists moved to the Watch center (Phase 37). */
export default function Page() {
  redirect("/watch/artists");
}
