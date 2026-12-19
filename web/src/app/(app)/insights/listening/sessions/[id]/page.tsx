import { SessionPage } from "@/components/insights/sessions/session-page";

/** Sonara Insights (Phase 43): one listening session, song by song. */
export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  return <SessionPage id={(await params).id} />;
}
