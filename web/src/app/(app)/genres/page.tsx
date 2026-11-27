import type { Metadata } from "next";
import { UnavailableFeature } from "@/components/layout/unavailable-feature";

export const metadata: Metadata = { title: "Genres" };

export default function Page() {
  return <UnavailableFeature feature="genres" />;
}
