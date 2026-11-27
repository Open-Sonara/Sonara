import type { Metadata } from "next";
import { UnavailableFeature } from "@/components/layout/unavailable-feature";

export const metadata: Metadata = { title: "Liked Songs" };

export default function Page() {
  return <UnavailableFeature feature="liked" />;
}
