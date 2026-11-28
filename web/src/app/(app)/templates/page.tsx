"use client";

import { Suspense } from "react";
import { TemplatesBrowser } from "@/components/templates/templates-browser";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <TemplatesBrowser />
    </Suspense>
  );
}
