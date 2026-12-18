"use client";

/**
 * Sonara Insights (Phase 43): a figure of the library (`LibraryFigure`) as a big number or as a row: its value, what it is
 * part of, how much of it is known, its explanation, and the list or page behind it.
 */
import type { LibraryFigure } from "@/lib/insights/w3/types";
import { checkHref } from "@/lib/insights/w3/details";
import { aboutText, figureNote, figureValue, writeValue } from "@/lib/insights/w3/words";
import type { Fact, KeyNumber } from "../w3/parts";

const hrefOf = (f: LibraryFigure, home: "library" | "quality") => (figureValue(f) === 0 ? null : f.check ? checkHref(f.check, home) : f.page);

/** The figures with these keys, in this order; what the answer doesn't have is left out. */
export const pick = (figures: readonly LibraryFigure[], keys: readonly string[]) => keys.flatMap((key) => figures.find((f) => f.key === key) ?? []);

export function keyNumber(figure: LibraryFigure, home: "library" | "quality" = "library", label = figure.label): KeyNumber {
  return { key: figure.key, label, value: figureValue(figure), unit: figure.unit, estimated: figure.basis === "estimated" && figureValue(figure) !== null, note: figureNote(figure), term: figure.definition, href: hrefOf(figure, home) };
}

/** `about`: what anybody uses, which is rounded. */
export function figureFact(figure: LibraryFigure, home: "library" | "quality" = "library", about = false): Fact {
  return { key: figure.key, label: figure.label, value: about ? aboutText(figure) : writeValue(figureValue(figure), figure.unit), note: figureNote(figure, about), term: figure.definition, href: hrefOf(figure, home) };
}
