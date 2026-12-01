// Calls from the gateway to Sonara: usage reports and budget top-ups, signed with the shared secret.
//
// POST {SONARA_URL}/api/v1/storage/gateway/{location id}/{kind}   kind: "usage" | "reserve"
// Headers: X-Sonara-Gateway-Timestamp, X-Sonara-Gateway-Signature (see token.js). Every body carries an `id`;
// Sonara processes an id once and answers a repeat with the first answer, so retries are safe.

import { callbackSignatureHeader } from "./token.js";

export class SonaraClient {
  /**
   * @param {{ baseUrl: string, locationId: string, secrets: string[], fetch?: typeof fetch, now?: () => number,
   *           timeoutMs?: number }} options
   */
  constructor({ baseUrl, locationId, secrets, fetch: fetchImpl, now, timeoutMs }) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.locationId = locationId;
    this.secrets = secrets.filter(Boolean);
    this.fetch = fetchImpl ?? ((...args) => fetch(...args));
    this.now = now ?? (() => Math.floor(Date.now() / 1000));
    this.timeoutMs = timeoutMs ?? 10_000;
  }

  url(kind) {
    return `${this.baseUrl}/api/v1/storage/gateway/${this.locationId}/${kind}`;
  }

  /** POST one signed body. Never throws: `{ ok, status, data }` (status 0 when Sonara couldn't be reached). */
  async post(kind, payload, { timeoutMs } = {}) {
    const body = JSON.stringify(payload);
    const timestamp = String(this.now());
    const signature = await callbackSignatureHeader(this.secrets, kind, this.locationId, timestamp, body);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs ?? this.timeoutMs);
    try {
      const response = await this.fetch(this.url(kind), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Sonara-Gateway-Timestamp": timestamp,
          "X-Sonara-Gateway-Signature": signature,
        },
        body,
        signal: controller.signal,
      });
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      return { ok: response.ok, status: response.status, data };
    } catch {
      return { ok: false, status: 0, data: null };
    } finally {
      clearTimeout(timer);
    }
  }
}
