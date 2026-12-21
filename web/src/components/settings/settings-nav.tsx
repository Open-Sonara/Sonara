"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Archive,
  ArrowRightLeft,
  AudioLines,
  AudioWaveform,
  Bell,
  Blend,
  ChartColumn,
  Clapperboard,
  Code2,
  Compass,
  Radar,
  Copy,
  FolderInput,
  Library,
  FolderOpen,
  GitBranch,
  Gauge,
  HardDrive,
  Hash,
  Hourglass,
  KeyRound,
  LayoutDashboard,
  Layers,
  Mail,
  MicVocal,
  MonitorSmartphone,
  MonitorSpeaker,
  Paintbrush,
  Palette,
  Plug,
  Puzzle,
  Rss,
  ScrollText,
  Shield,
  Server,
  ShieldCheck,
  SlidersHorizontal,
  Smartphone,
  Tags,
  UserRound,
  Users,
  Waves,
  Workflow,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import type { Permission, User } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasAnyPermission, hasPermission } from "@/lib/auth/permissions";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { blendPageBuilt } from "@/lib/blend/nav";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { migrationSettingsAvailable } from "@/lib/migration/nav";
import { VIZ_SERVER_SETTINGS, VIZ_SETTINGS, vizBuilt } from "@/lib/viz-app/nav";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { cn } from "@/lib/utils";
import { EmptyState } from "@/components/ui/states";
import { useModuleItems } from "@/components/modules/use-extensions";

export interface SettingsSection {
  href: string;
  label: string;
  icon: LucideIcon;
  permission?: Permission;
  /** Listed for people with any of these (instead of one `permission`). */
  anyPermission?: Permission[];
  /** False: the page isn't built on this server yet, so it isn't listed (no placeholder). */
  available?: boolean;
  /** Not listed for demo guests (the server refuses them everything on the page). */
  hiddenForDemoGuests?: boolean;
}

/** Whether `section` is listed for `user` (its permissions, its availability, and demo guests). */
export function sectionVisible(section: SettingsSection, user: Pick<User, "permissions"> | null | undefined, demoGuest: boolean): boolean {
  if (section.available === false) return false;
  if (section.permission && !hasPermission(user, section.permission)) return false;
  if (section.anyPermission && !hasAnyPermission(user, section.anyPermission)) return false;
  return !(demoGuest && section.hiddenForDemoGuests);
}

export const ACCOUNT_SECTIONS: SettingsSection[] = [
  { href: "/settings/profile", label: "Profile", icon: UserRound },
  { href: "/settings/account", label: "Account", icon: KeyRound },
  { href: "/settings/appearance", label: "Appearance", icon: Palette },
  { href: "/settings/workspace", label: "Sidebar and layout", icon: LayoutDashboard },
  { href: "/settings/playback", label: "Playback", icon: SlidersHorizontal },
  { href: "/settings/devices", label: "Devices", icon: MonitorSpeaker, permission: "library.stream" },
  // Phase 39: app passwords and API keys for Subsonic and OpenSubsonic apps
  { href: "/settings/subsonic", label: "Subsonic apps", icon: Smartphone, permission: "subsonic.use", hiddenForDemoGuests: true },
  { href: "/settings/recommendations", label: "Recommendations", icon: Compass },
  { href: "/settings/discovery", label: "Discovery", icon: Radar },
  { href: "/settings/notifications", label: "Notifications", icon: Bell },
  { href: "/settings/privacy", label: "Privacy", icon: Shield },
  // Phase 43: your Insights preferences; administrators find the `insights` settings group on the same page
  { href: "/insights/settings", label: "Insights", icon: ChartColumn, permission: "library.stream", available: insightsPageBuilt("settings") },
  // Phase 44: your settings are in the Visualizer's center (listed once U1's page works)
  { href: VIZ_SETTINGS, label: "Visualizer", icon: Waves, permission: "library.stream", available: vizBuilt("settings") },
  { href: "/settings/sessions", label: "Sessions", icon: MonitorSmartphone },
  { href: "/settings/integrations", label: "Integrations", icon: Plug },
  { href: "/settings/videos", label: "Videos", icon: Clapperboard, permission: "library.stream" },
  { href: "/settings/developer", label: "Developer", icon: Code2 },
];

/** Phase 27: listed only when an enabled module has settings panels you may see. */
export const MODULE_SETTINGS_SECTION: SettingsSection = { href: "/settings/module-settings", label: "Module settings", icon: Puzzle };

export const ADMIN_SECTIONS: SettingsSection[] = [
  { href: "/settings/overview", label: "Overview", icon: Gauge, permission: "system.view" },
  { href: "/settings/users", label: "Users", icon: Users, permission: "users.manage" },
  { href: "/settings/invites", label: "Invites", icon: Mail, permission: "users.manage" },
  { href: "/settings/library", label: "Library folders", icon: FolderOpen, permission: "library.manage" },
  { href: "/settings/duplicates", label: "Duplicates", icon: Copy, permission: "library.manage" },
  { href: "/settings/inbox", label: "Inbox", icon: FolderInput, permission: "library.manage" },
  { href: "/settings/compilations", label: "Compilations", icon: Library, permission: "library.manage" },
  { href: "/settings/genres", label: "Genres", icon: Tags, permission: "metadata.edit" },
  { href: "/settings/tags", label: "Tags", icon: Hash, permission: "metadata.edit" },
  { href: "/settings/metadata", label: "Metadata", icon: Layers, permission: "metadata.edit" },
  { href: "/settings/analysis", label: "Audio analysis", icon: AudioWaveform, permission: "metadata.edit" },
  { href: "/settings/recognition", label: "Recognition", icon: AudioLines, permission: "metadata.edit" },
  { href: "/settings/versions", label: "Versions", icon: GitBranch, permission: "metadata.edit" },
  { href: "/settings/lyrics", label: "Lyrics", icon: MicVocal, permission: "metadata.edit" },
  { href: "/settings/acquisition", label: "Acquisition", icon: ShieldCheck, permission: "acquisition.manage" },
  { href: "/settings/flow", label: "Flow", icon: Workflow, anyPermission: ["flow.manage", "system.manage"] },
  // Phase 38: the `migration` settings group lives in the Migration center (listed once MX's page works)
  { href: "/migration/settings", label: "Migration", icon: ArrowRightLeft, permission: "migration.manage", available: migrationSettingsAvailable() },
  // Phase 42: the `blend` settings group lives in the Blend center's settings (listed once W1's page works)
  { href: "/blends/settings", label: "Blend", icon: Blend, permission: "system.manage", available: blendPageBuilt("settings") },
  // Phase 41: the `timemachine` settings group lives in the Time Machine center's settings
  { href: "/time-machine/settings", label: "Time Machine", icon: Hourglass, permission: "system.manage", available: timeMachinePageBuilt("settings") },
  // Phase 44: the `visualizer` settings group
  { href: VIZ_SERVER_SETTINGS, label: "Visualizer", icon: Waves, permission: "system.manage" },
  { href: "/settings/subscriptions", label: "Subscriptions", icon: Rss, permission: "system.manage" },
  { href: "/settings/server", label: "Server settings", icon: Server, permission: "system.manage" },
  { href: "/settings/modules", label: "Modules", icon: Puzzle, permission: "system.manage" },
  { href: "/settings/themes", label: "Themes", icon: Paintbrush, permission: "system.manage" },
  { href: "/settings/sso", label: "Single sign-on", icon: KeyRound, permission: "system.manage" },
  { href: "/settings/storage", label: "Storage", icon: HardDrive, permission: "storage.manage" },
  // Phase 40: backups live in the Vault center
  { href: "/vault", label: "Backups", icon: Archive, permission: "vault.manage" },
  { href: "/settings/maintenance", label: "Maintenance", icon: Wrench, permission: "system.manage" },
  { href: "/settings/system", label: "System status", icon: Activity, permission: "system.view" },
  { href: "/settings/audit", label: "Audit log", icon: ScrollText, permission: "audit.view" },
];

function NavLink({ section, active }: { section: SettingsSection; active: boolean }) {
  const Icon = section.icon;
  return (
    <Link
      href={section.href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex h-9 shrink-0 items-center gap-2.5 rounded-lg px-3 text-sm font-medium outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
        active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
      )}
    >
      <Icon className={cn("size-4", active && "text-brand-text")} aria-hidden />
      {section.label}
    </Link>
  );
}

export function SettingsNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const demoGuest = useGuestDemo() !== null;
  const admin = ADMIN_SECTIONS.filter((s) => sectionVisible(s, user, demoGuest));
  const modulePanels = useModuleItems("settings_panels").length > 0;
  const accountSections = ACCOUNT_SECTIONS.filter((s) => sectionVisible(s, user, demoGuest));
  const account = modulePanels ? [...accountSections, MODULE_SETTINGS_SECTION] : accountSections;
  const isActive = (href: string) => pathname === href || pathname.startsWith(`${href}/`);

  return (
    <nav aria-label="Settings" className="min-w-0">
      {/* Phones: horizontally scrolling chips */}
      <ul className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:hidden">
        {[...account, ...admin].map((section) => (
          <li key={section.href}>
            <NavLink section={section} active={isActive(section.href)} />
          </li>
        ))}
      </ul>
      {/* Larger screens: grouped vertical list */}
      <div className="hidden gap-5 md:grid">
        <div className="grid gap-1">
          <p className="px-3 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">Account</p>
          <ul className="grid gap-0.5">
            {account.map((section) => (
              <li key={section.href}>
                <NavLink section={section} active={isActive(section.href)} />
              </li>
            ))}
          </ul>
        </div>
        {admin.length > 0 && (
          <div className="grid gap-1">
            <p className="px-3 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">Administration</p>
            <ul className="grid gap-0.5">
              {admin.map((section) => (
                <li key={section.href}>
                  <NavLink section={section} active={isActive(section.href)} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </nav>
  );
}

/** Renders children only when the user holds `permission` (or any of several); otherwise an honest message. */
export function RequirePermission({ permission, children }: { permission: Permission | Permission[]; children: ReactNode }) {
  const user = useCurrentUser();
  if (Array.isArray(permission) ? hasAnyPermission(user, permission) : hasPermission(user, permission)) return <>{children}</>;
  return (
    <EmptyState
      icon={KeyRound}
      title="You don’t have access to this page"
      description="This section is for administrators. If you think you should have access, ask an administrator to change your role."
    />
  );
}
