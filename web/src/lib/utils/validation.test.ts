import { describe, expect, it } from "vitest";
import { foregroundForAccent, contrastRatio } from "@/lib/theme/color";
import { formatBytes, formatDuration, greetingForHour } from "./format";
import { DEFAULT_TEMPLATE_SAMPLE, renderTemplatePreview, validateOrganizationTemplate } from "./template";
import {
  fieldErrorsFromApi,
  passwordRules,
  validateAccountForm,
  validateCustomBitrate,
  validateEmail,
  validateHexColor,
  validateIntegerRange,
  validatePassword,
  validateStorageLimit,
  validateTranscodingBitrates,
  validateUsername,
} from "./validation";

describe("account validation", () => {
  it("validates usernames per the documented rule", () => {
    expect(validateUsername("zoey")).toBeNull();
    expect(validateUsername("z.o-e_y9")).toBeNull();
    expect(validateUsername("zo")).toMatch(/3–32/);
    expect(validateUsername("a".repeat(33))).toMatch(/3–32/);
    expect(validateUsername("zoey hart")).toMatch(/letters/);
    expect(validateUsername("")).toMatch(/Enter/);
  });

  it("enforces the password policy", () => {
    expect(validatePassword("short", "zoey")).toMatch(/at least 10/);
    expect(validatePassword("a".repeat(257), "zoey")).toMatch(/at most 256/);
    expect(validatePassword("zoeyzoeyzo", "zoeyzoeyzo")).toMatch(/same as the username/);
    expect(validatePassword("ZoeyZoeyZo", "zoeyzoeyzo")).toMatch(/same as the username/);
    expect(validatePassword("correct horse battery", "zoey")).toBeNull();
  });

  it("reports live policy hints", () => {
    expect(passwordRules("", "zoey").map((r) => r.met)).toEqual([false, false]);
    expect(passwordRules("long enough pass", "zoey").map((r) => r.met)).toEqual([true, true]);
    expect(passwordRules("zoeyzoeyzoey", "zoeyzoeyzoey").map((r) => r.met)).toEqual([true, false]);
  });

  it("validates a full account form including confirmation and email", () => {
    expect(
      validateAccountForm({ username: "zoey", password: "correct horse", confirmPassword: "correct horse", email: "" }),
    ).toEqual({});
    const errors = validateAccountForm({
      username: "z",
      password: "short",
      confirmPassword: "different",
      email: "not-an-email",
    });
    expect(Object.keys(errors).sort()).toEqual(["confirm_password", "email", "password", "username"]);
  });

  it("validates optional email", () => {
    expect(validateEmail("")).toBeNull();
    expect(validateEmail("", { required: true })).toMatch(/Enter/);
    expect(validateEmail("me@example.org")).toBeNull();
    expect(validateEmail("me@")).toMatch(/valid/);
  });
});

describe("settings validation", () => {
  it("requires bitrates in range and ordered", () => {
    expect(validateTranscodingBitrates({ high_kbps: 256, standard_kbps: 160, data_saver_kbps: 64 })).toEqual({});
    expect(validateTranscodingBitrates({ high_kbps: 600, standard_kbps: 160, data_saver_kbps: 16 })).toEqual({
      "transcoding.high_kbps": expect.stringMatching(/32 and 512/),
      "transcoding.data_saver_kbps": expect.stringMatching(/32 and 512/),
    });
    expect(validateTranscodingBitrates({ high_kbps: 128, standard_kbps: 160, data_saver_kbps: 200 })).toEqual({
      "transcoding.standard_kbps": expect.stringMatching(/not exceed high/),
      "transcoding.data_saver_kbps": expect.stringMatching(/not exceed standard/),
    });
    expect(validateTranscodingBitrates({ high_kbps: 128.5, standard_kbps: 64, data_saver_kbps: 32 })).toHaveProperty(
      "transcoding.high_kbps",
    );
  });

  it("validates the custom bitrate, storage limit, ranges and hex colours", () => {
    expect(validateCustomBitrate(null)).toMatch(/Enter/);
    expect(validateCustomBitrate(320)).toBeNull();
    expect(validateCustomBitrate(16)).toMatch(/32 and 512/);
    expect(validateStorageLimit(null)).toBeNull();
    expect(validateStorageLimit(0)).toMatch(/positive/);
    expect(validateStorageLimit(500)).toBeNull();
    expect(validateIntegerRange(10, 15, 10080)).toMatch(/15 and 10080/);
    expect(validateIntegerRange(24, 0, 23)).toMatch(/0 and 23/);
    expect(validateIntegerRange(4, 0, 23)).toBeNull();
    expect(validateHexColor("#ff7a45")).toBeNull();
    expect(validateHexColor("#fff")).toMatch(/six-digit/);
    expect(validateHexColor("ff7a45")).toMatch(/six-digit/);
  });

  it("normalises API field paths", () => {
    expect(
      fieldErrorsFromApi({ "body.username": ["taken"], "transcoding.high_kbps": ["too high", "must be integer"] }),
    ).toEqual({ username: "taken", "transcoding.high_kbps": "too high must be integer" });
    expect(fieldErrorsFromApi(undefined)).toEqual({});
  });
});

describe("organization template", () => {
  it("accepts the documented default", () => {
    expect(validateOrganizationTemplate("{album_artist}/{album}/{disc_track} - {title}")).toBeNull();
  });

  it("rejects unsafe or invalid templates", () => {
    expect(validateOrganizationTemplate("{album}/{artist}")).toMatch(/\{title\}/);
    expect(validateOrganizationTemplate("/music/{title}")).toMatch(/relative/);
    expect(validateOrganizationTemplate("C:\\{title}")).toMatch(/relative/);
    expect(validateOrganizationTemplate("{artist}/../{title}")).toMatch(/not allowed/);
    expect(validateOrganizationTemplate("{artist}..{title}")).toMatch(/not allowed/);
    expect(validateOrganizationTemplate("{artst}/{title}")).toMatch(/Unknown placeholder: \{artst\}/);
    expect(validateOrganizationTemplate("{artist/{title}")).toMatch(/braces/);
    expect(validateOrganizationTemplate("   ")).toMatch(/Enter/);
  });

  it("renders a live example path", () => {
    expect(renderTemplatePreview("{artist}/{album}/{track} - {title}")).toBe("Artist/Album/01 - Title.flac");
    expect(renderTemplatePreview("{album_artist}/{year} - {album}/{disc_track} {title}")).toBe(
      "Artist/2024 - Album/01 Title.flac",
    );
    expect(renderTemplatePreview("")).toBe("");
    // An original has no version type, so a {version_type}/ folder disappears.
    expect(renderTemplatePreview("{version_type}/{performing_artist}/{title}")).toBe("Artist/Title.flac");
    expect(renderTemplatePreview("{version_type}/{title}", { ...DEFAULT_TEMPLATE_SAMPLE, version_type: "Nightcore" })).toBe("Nightcore/Title.flac");
    expect(validateOrganizationTemplate("{original_artist}/{remix_artist}/{editor}/{composition_id}/{title}")).toBeNull();
  });
});

describe("formatting and colour helpers", () => {
  it("formats bytes, durations and greetings", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 ** 4)).toBe("5.0 TB");
    expect(formatBytes(null)).toBe("—");
    expect(formatDuration(65)).toBe("1:05");
    expect(formatDuration(3725)).toBe("1:02:05");
    expect(greetingForHour(8)).toBe("Good morning");
    expect(greetingForHour(13)).toBe("Good afternoon");
    expect(greetingForHour(20)).toBe("Good evening");
    expect(greetingForHour(2)).toBe("Up late");
  });

  it("picks an accessible foreground for accents", () => {
    expect(foregroundForAccent("#ff7a45")).toBe("#0b0d10");
    expect(foregroundForAccent("#1d3a8a")).toBe("#ffffff");
    expect(contrastRatio("#ff7a45", foregroundForAccent("#ff7a45"))).toBeGreaterThanOrEqual(4.5);
  });
});
