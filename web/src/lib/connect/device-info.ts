import type { DeviceType } from "@/lib/api/types";
import type { SonaraDesktopBridge } from "@/lib/desktop/bridge";

export const CLIENT_NAME = "Sonara Web";
export const CLIENT_VERSION = process.env.NEXT_PUBLIC_SONARA_WEB_VERSION || "0.0.0";

export interface DeviceDescription {
  name: string;
  device_type: Extract<DeviceType, "browser" | "mobile" | "tablet" | "desktop">;
}

export interface ClientDescription extends DeviceDescription {
  client_name: string;
  client_version: string;
}

/** The Sonara desktop app: named after the computer, with the app's own name and version (the server's limits apply). */
export function describeDesktop(bridge: Pick<SonaraDesktopBridge, "deviceName" | "clientName" | "appVersion">): ClientDescription {
  const text = (value: unknown, max: number) => (typeof value === "string" ? value.trim().slice(0, max) : "");
  return {
    name: text(bridge.deviceName, 64) || "Sonara Desktop",
    device_type: "desktop",
    client_name: text(bridge.clientName, 64) || "Sonara Desktop",
    client_version: text(bridge.appVersion, 32) || "0.0.0",
  };
}

function browserName(ua: string): string {
  if (/Edg(e|A|iOS)?\//.test(ua)) return "Edge";
  if (/OPR\/|Opera/.test(ua)) return "Opera";
  if (/SamsungBrowser\//.test(ua)) return "Samsung Internet";
  if (/Firefox\/|FxiOS\//.test(ua)) return "Firefox";
  if (/Chrome\/|CriOS\/|Chromium\//.test(ua)) return "Chrome";
  if (/Safari\//.test(ua) && /Version\//.test(ua)) return "Safari";
  return "Browser";
}

/**
 * A readable name and type for this browser ("Chrome on Windows", "Safari on iPhone").
 * iPads report themselves as Macs; a touch screen with several touch points gives them away.
 */
export function describeDevice(ua: string, maxTouchPoints = 0): DeviceDescription {
  const browser = browserName(ua);
  const ipad = /iPad/.test(ua) || (/Macintosh/.test(ua) && maxTouchPoints > 1);
  if (/iPhone|iPod/.test(ua)) return { name: `${browser} on iPhone`, device_type: "mobile" };
  if (ipad) return { name: `${browser} on iPad`, device_type: "tablet" };
  if (/Android/.test(ua)) {
    const mobile = /Mobile/.test(ua);
    return { name: `${browser} on Android`, device_type: mobile ? "mobile" : "tablet" };
  }
  const os = /Windows/.test(ua)
    ? "Windows"
    : /CrOS/.test(ua)
      ? "ChromeOS"
      : /Macintosh|Mac OS X/.test(ua)
        ? "Mac"
        : /Linux/.test(ua)
          ? "Linux"
          : null;
  return { name: os ? `${browser} on ${os}` : browser, device_type: "browser" };
}

const storageKey = (userId: string) => `sonara.connect.device.${userId}`;

/** The device id this browser registered for the user, if any (local storage, per signed-in user). */
export function readStoredDeviceId(userId: string): string | null {
  try {
    const value = window.localStorage.getItem(storageKey(userId));
    return value && /^[0-9a-f-]{36}$/i.test(value) ? value : null;
  } catch {
    return null;
  }
}

const kindKey = (userId: string) => `sonara.connect.device-type.${userId}`;

/** The type the stored device was registered with ("desktop", "browser"…); null for devices from before it was kept. */
export function readStoredDeviceType(userId: string): string | null {
  try {
    return window.localStorage.getItem(kindKey(userId));
  } catch {
    return null;
  }
}

export function storeDeviceType(userId: string, type: string | null): void {
  try {
    if (type) window.localStorage.setItem(kindKey(userId), type);
    else window.localStorage.removeItem(kindKey(userId));
  } catch {
    // Storage blocked: nothing to keep.
  }
}

export function storeDeviceId(userId: string, deviceId: string | null): void {
  try {
    if (deviceId) window.localStorage.setItem(storageKey(userId), deviceId);
    else window.localStorage.removeItem(storageKey(userId));
  } catch {
    // Storage blocked: the id lives for this page only and the browser registers again next time.
  }
}

