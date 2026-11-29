"use client";

import type { DemoFeatures } from "@/lib/api/types";
import { useAuth } from "./auth-provider";
import { demoRestriction, guestDemo, type DemoFeature } from "./demo";

/** The demo state when you're a demo guest; null otherwise. */
export function useGuestDemo(): DemoFeatures | null {
  return guestDemo(useAuth().features);
}

/** "Not available in the demo" when you're a guest that can't use `feature`; null otherwise. */
export function useDemoRestriction(feature: DemoFeature): string | null {
  return demoRestriction(useAuth().features, feature);
}
