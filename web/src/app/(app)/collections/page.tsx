import { redirect } from "next/navigation";

/** The Collections overview (B5) replaces this; until then the center opens on My collections. */
export default function CollectionsIndexPage() {
  redirect("/collections/mine");
}
