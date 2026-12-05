import { redirect } from "next/navigation";

/** Upcoming releases moved to Sonara Watch (Phase 37): `/watch/upcoming`. */
export default function Page() {
  redirect("/watch/upcoming");
}
