import { describe, expect, it } from "vitest";
import type { FlowValueType } from "../types";
import { conditionPicker, conditionPickerTypes, pickerFitsOperator } from "./fields";

const f = (id: string, type: FlowValueType, entity: string | null, subject?: string) => ({ id, type, entity, ...(subject === undefined ? {} : { subject }) });

describe("condition value pickers", () => {
  it("offers a picker when the field's values name items", () => {
    expect(conditionPicker(f("track.playlist_ids", "list", "playlist", "track"))).toBe("playlist");
    expect(conditionPicker(f("track.library_root_id", "text", "library_root", "track"))).toBe("library_root");
    expect(conditionPicker(f("track.version_types", "list", "version_type", "track"))).toBe("version_type");
    // With `subject`, the entity always describes the values.
    expect(conditionPicker(f("track.similar_to", "text", "track", "track"))).toBe("track");
  });

  it("reads catalogues without `subject`, where `entity` was what the field reads", () => {
    // Core's starter fields: entity names what's read, so there's no picker.
    expect(conditionPicker(f("track.title", "text", "track"))).toBeNull();
    expect(conditionPicker(f("track.genre", "list", "track"))).toBeNull();
    expect(conditionPicker(f("listening.play_count", "number", "track"))).toBeNull();
    expect(conditionPicker(f("track.playlist_ids", "list", "playlist"))).toBe("playlist");
  });

  it("offers no picker for numbers and dates, entities that aren't picker types, or none at all", () => {
    expect(conditionPicker(f("track.duration", "duration", "track", "track"))).toBeNull();
    expect(conditionPicker(f("system.free_bytes", "bytes", null, "system"))).toBeNull();
    expect(conditionPicker(f("listening.skips", "text", "listening", "listening"))).toBeNull();
    expect(conditionPicker(undefined)).toBeNull();
  });

  it("uses pickers for single-item comparisons only", () => {
    expect((["eq", "ne", "contains", "not_contains"] as const).every((op) => pickerFitsOperator(op))).toBe(true);
    expect(pickerFitsOperator("matches")).toBe(false);
    expect(pickerFitsOperator("starts_with")).toBe(false);
  });

  it("lists the picker types a catalogue's fields need", () => {
    const fields = [f("track.title", "text", "track"), f("track.playlist_ids", "list", "playlist", "track"), f("track.library_root_id", "enum", "library_root", "track"), f("track.in_playlist", "list", "playlist", "track")].map(
      (x) => ({ label: x.id, group: "Music", operators: [], ...x }),
    );
    expect(conditionPickerTypes({ fields }).sort()).toEqual(["library_root", "playlist"]);
  });
});
