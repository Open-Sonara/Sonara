/** MilkDrop's `.milk` files (versions 1 and 2). The text stays in the preset as it came; `exportMilkdrop` gives it back. */
import type { PresetDocument } from "../scene/types";
import { importMilkFamily, type MilkCredits, type MilkImport, milkTextOf } from "./milk/import";

export type { MilkCredits, MilkImport };

export function importMilkdrop(text: string, credits: MilkCredits = {}): MilkImport {
  return importMilkFamily(text, "milk", credits);
}

/**
 * The `.milk` text of a preset made by `importMilkdrop`, or null: with \n line ends, and shortened when it had to be.
 * The file as it came is what the server keeps.
 */
export function exportMilkdrop(preset: PresetDocument): string | null {
  return milkTextOf(preset, "milk");
}
