import type { ImportAfterMatch } from "@/lib/api/types";

export interface AfterMatchChoice {
  value: ImportAfterMatch;
  label: string;
  description: string;
  /** Why it can't be chosen right now (no permission, demo), or null. */
  unavailable: string | null;
}

/**
 * What a one-time import can do with the tracks you don't have, once it has matched the list against your library.
 * A YouTube playlist import already points at each video, so there is nothing to look for: only "download" applies.
 */
export function afterMatchChoices({ canDownload, demoReason, youtube = false }: { canDownload: boolean; demoReason: string | null; youtube?: boolean }): AfterMatchChoice[] {
  const noDownload = demoReason ?? (canDownload ? null : "You don’t have permission to request downloads.");
  const choices: AfterMatchChoice[] = [
    {
      value: "match",
      label: "Only check my library",
      description: youtube
        ? "See which videos you already have. The others stay as gaps you can download later from the import."
        : "See which tracks you already have. The missing ones stay as gaps you can fill in later.",
      unavailable: null,
    },
  ];
  if (!youtube)
    choices.push({
      value: "find",
      label: "Look for the missing tracks",
      description: "Sonara searches for each missing track and shows what it found, for you to review. Nothing is downloaded.",
      unavailable: demoReason,
    });
  choices.push({
    value: "download",
    label: youtube ? "Download the videos I don’t have" : "Download the missing tracks",
    description: youtube
      ? "Each missing video is downloaded as audio and added to your library."
      : "Sonara searches for each missing track and downloads the confident matches. Uncertain ones wait for your review.",
    unavailable: noDownload,
  });
  return choices;
}

/** A choice that is no longer available (e.g. switching to a YouTube import) falls back to matching only. */
export function validAfterMatch(value: ImportAfterMatch, choices: AfterMatchChoice[]): ImportAfterMatch {
  return choices.some((c) => c.value === value && !c.unavailable) ? value : "match";
}
