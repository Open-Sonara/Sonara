import type { Metadata } from "next";
import { UnavailableFeature } from "@/components/layout/unavailable-feature";

export const metadata: Metadata = { title: "Discover" };

export default function Page() {
  return <UnavailableFeature feature="discover" />;
}
