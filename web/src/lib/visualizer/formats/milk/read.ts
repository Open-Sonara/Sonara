import { readMilk } from "./file";
import { readConverted } from "./json";
import type { ReadResult } from "./preset";

/** A preset of either kind. */
export const readPreset = (text: string): ReadResult => (/^\s*\{/.test(text) ? readConverted(text) : readMilk(text));
