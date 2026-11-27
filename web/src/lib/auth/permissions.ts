import type { Permission, User } from "@/lib/api/types";

export function hasPermission(user: Pick<User, "permissions"> | null | undefined, permission: Permission): boolean {
  return Boolean(user?.permissions?.includes(permission));
}

export function hasAnyPermission(
  user: Pick<User, "permissions"> | null | undefined,
  permissions: readonly Permission[],
): boolean {
  return permissions.some((p) => hasPermission(user, p));
}

export const ROLE_LABELS: Record<string, string> = {
  admin: "Administrator",
  library_manager: "Library manager",
  user: "User",
  restricted: "Restricted",
};

export function roleLabel(code: string): string {
  return ROLE_LABELS[code] ?? code;
}
