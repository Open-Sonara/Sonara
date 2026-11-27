import type { Metadata } from "next";
import type { ReactNode } from "react";
import { SettingsNav } from "@/components/settings/settings-nav";

export const metadata: Metadata = { title: { default: "Settings", template: "%s · Settings · Sonara" } };

export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <div className="grid gap-6 pt-4 md:pt-6">
      <h1 className="text-2xl font-semibold tracking-[-0.02em] md:text-3xl">Settings</h1>
      <div className="grid min-w-0 grid-cols-1 gap-6 md:grid-cols-[13rem_minmax(0,1fr)] md:gap-10">
        <SettingsNav />
        <div className="min-w-0">{children}</div>
      </div>
    </div>
  );
}
