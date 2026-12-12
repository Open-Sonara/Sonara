import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ENTITY_FIELD_TYPES } from "@/lib/flow/editor/fields";
import { VAULT_PICKER_TYPES, vaultPickerApi, vaultPickerKeys } from "./flow";
import { vaultKeys } from "./realtime";

describe("vault Flow pickers", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ items: [] }), { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  afterEach(() => vi.unstubAllGlobals());

  it("are entity pickers whose lists sit under the Vault keys", () => {
    for (const type of Object.keys(VAULT_PICKER_TYPES)) expect(ENTITY_FIELD_TYPES.has(type as never)).toBe(true);
    expect(vaultPickerKeys.choices("policy").slice(0, 1)).toEqual([...vaultKeys.all]);
  });

  it("reads the choices route of each type", async () => {
    await vaultPickerApi.choices("recovery_point");
    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe("/api/v1/vault/choices/recovery_point");
  });
});
