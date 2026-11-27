"use client";

import { Gate } from "@/components/layout/gate";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { SetupWizard } from "@/components/setup/setup-wizard";

export default function SetupPage() {
  return (
    <Gate area="setup" fallback={<CenteredCardSkeleton />}>
      <SetupWizard />
    </Gate>
  );
}
