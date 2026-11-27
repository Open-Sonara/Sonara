/**
 * Client-side validation helpers. They mirror the documented server rules
 * (docs/API.md, docs/DATABASE.md) so users get immediate feedback; the server
 * remains authoritative and its `details.fields` errors are mapped onto the
 * same field names.
 */

export type FieldErrors = Record<string, string>;

export const USERNAME_PATTERN = /^[a-z0-9_.-]+$/i;
export const PASSWORD_MIN = 10;
export const PASSWORD_MAX = 256;
export const BITRATE_MIN = 32;
export const BITRATE_MAX = 512;

export function hasErrors(errors: FieldErrors): boolean {
  return Object.keys(errors).length > 0;
}

export function validateUsername(username: string): string | null {
  const value = username.trim();
  if (!value) return "Enter a username.";
  if (value.length < 3 || value.length > 32) return "Use 3–32 characters.";
  if (!USERNAME_PATTERN.test(value)) return "Use letters, numbers, dots, dashes or underscores only.";
  return null;
}

export function validateEmail(email: string, { required = false } = {}): string | null {
  const value = email.trim();
  if (!value) return required ? "Enter an email address." : null;
  if (value.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) return "Enter a valid email address.";
  return null;
}

export interface PasswordRule {
  id: "length" | "not_username";
  label: string;
  met: boolean;
}

/** Live policy hints shown under password fields. */
export function passwordRules(password: string, username: string): PasswordRule[] {
  const lengthOk = password.length >= PASSWORD_MIN && password.length <= PASSWORD_MAX;
  const differs =
    password.length > 0 && password.trim().toLowerCase() !== username.trim().toLowerCase();
  return [
    { id: "length", label: `${PASSWORD_MIN}–${PASSWORD_MAX} characters`, met: lengthOk },
    { id: "not_username", label: "Different from the username", met: differs },
  ];
}

export function validatePassword(password: string, username: string): string | null {
  if (!password) return "Enter a password.";
  if (password.length < PASSWORD_MIN) return `Use at least ${PASSWORD_MIN} characters.`;
  if (password.length > PASSWORD_MAX) return `Use at most ${PASSWORD_MAX} characters.`;
  if (username && password.trim().toLowerCase() === username.trim().toLowerCase()) {
    return "The password must not be the same as the username.";
  }
  return null;
}

export function validatePasswordConfirmation(password: string, confirmation: string): string | null {
  if (!confirmation) return "Repeat the password.";
  if (password !== confirmation) return "Passwords do not match.";
  return null;
}

/** Validates an account form (setup admin, registration, admin create user). */
export function validateAccountForm(values: {
  username: string;
  password: string;
  confirmPassword?: string;
  email?: string;
  displayName?: string;
}): FieldErrors {
  const errors: FieldErrors = {};
  const username = validateUsername(values.username);
  if (username) errors.username = username;
  const password = validatePassword(values.password, values.username);
  if (password) errors.password = password;
  if (values.confirmPassword !== undefined) {
    const confirm = validatePasswordConfirmation(values.password, values.confirmPassword);
    if (confirm) errors.confirm_password = confirm;
  }
  if (values.email !== undefined) {
    const email = validateEmail(values.email);
    if (email) errors.email = email;
  }
  if (values.displayName !== undefined && values.displayName.trim().length > 64) {
    errors.display_name = "Use at most 64 characters.";
  }
  return errors;
}

function isIntegerInRange(value: number, min: number, max: number): boolean {
  return Number.isInteger(value) && value >= min && value <= max;
}

export function validateBitrate(value: number): string | null {
  if (!Number.isFinite(value)) return "Enter a bitrate.";
  if (!isIntegerInRange(value, BITRATE_MIN, BITRATE_MAX)) {
    return `Use a whole number between ${BITRATE_MIN} and ${BITRATE_MAX} kbps.`;
  }
  return null;
}

/** Transcoding bitrates: each 32–512 kbps, data saver ≤ standard ≤ high. */
export function validateTranscodingBitrates(values: {
  high_kbps: number;
  standard_kbps: number;
  data_saver_kbps: number;
}): FieldErrors {
  const errors: FieldErrors = {};
  const keys = ["high_kbps", "standard_kbps", "data_saver_kbps"] as const;
  for (const key of keys) {
    const error = validateBitrate(values[key]);
    if (error) errors[`transcoding.${key}`] = error;
  }
  if (!hasErrors(errors)) {
    if (values.standard_kbps > values.high_kbps) {
      errors["transcoding.standard_kbps"] = "Standard must not exceed high quality.";
    }
    if (values.data_saver_kbps > values.standard_kbps) {
      errors["transcoding.data_saver_kbps"] = "Data saver must not exceed standard quality.";
    }
  }
  return errors;
}

export function validateStorageLimit(value: number | null): string | null {
  if (value === null) return null;
  if (!Number.isFinite(value) || value <= 0) return "Enter a positive number of gigabytes, or leave it unlimited.";
  return null;
}

export function validateIntegerRange(value: number, min: number, max: number, label = "value"): string | null {
  if (!Number.isFinite(value)) return `Enter a ${label}.`;
  if (!isIntegerInRange(value, min, max)) return `Use a whole number between ${min} and ${max}.`;
  return null;
}

export function validateHexColor(value: string): string | null {
  if (!/^#[0-9a-f]{6}$/i.test(value.trim())) return "Use a six-digit hex colour such as #ff7a45.";
  return null;
}

export function validateCustomBitrate(value: number | null): string | null {
  if (value === null || !Number.isFinite(value)) return "Enter a bitrate for the custom quality.";
  return validateBitrate(value);
}

/** Normalises a server field path (`body.transcoding.high_kbps`) to our field keys. */
export function normalizeFieldPath(path: string): string {
  return path.replace(/^(body|query|path)\./, "");
}

/** Converts `details.fields` from an API error into one message per field. */
export function fieldErrorsFromApi(fields: Record<string, string[]> | undefined | null): FieldErrors {
  const errors: FieldErrors = {};
  if (!fields) return errors;
  for (const [path, messages] of Object.entries(fields)) {
    const message = Array.isArray(messages) ? messages.filter(Boolean).join(" ") : String(messages);
    if (message) errors[normalizeFieldPath(path)] = message;
  }
  return errors;
}
