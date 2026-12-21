/**
 * MilkDrop presets converted for Butterchurn (JSON). Equations come from their `*_eel` text when it's there, else from
 * the JavaScript, read by a parser of its own and never run. `exportButterchurn` gives the text back as it came.
 */
import type { PresetDocument } from "../scene/types";
import { importMilkFamily, type MilkCredits, type MilkImport, milkTextOf } from "./milk/import";

export type { MilkCredits, MilkImport };

export function importButterchurn(text: string, credits: MilkCredits = {}): MilkImport {
  return importMilkFamily(text, "json", credits);
}

/** The JSON text of a preset made by `importButterchurn`, or null. */
export function exportButterchurn(preset: PresetDocument): string | null {
  return milkTextOf(preset, "json");
}
