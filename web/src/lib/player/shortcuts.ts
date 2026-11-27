export const SEEK_STEP_SECONDS = 5;

export type ShortcutAction =
  | { type: "toggle" }
  | { type: "seek"; delta: number }
  | { type: "next" }
  | { type: "previous" }
  | { type: "mute" };

type KeyInput = Pick<KeyboardEvent, "key" | "shiftKey" | "ctrlKey" | "metaKey" | "altKey" | "repeat"> & {
  target: EventTarget | null;
};

function asElement(target: EventTarget | null): Element | null {
  return target && typeof (target as Element).closest === "function" ? (target as Element) : null;
}

/** True when keystrokes should go to a text field rather than the player. */
export function isTypingTarget(target: EventTarget | null): boolean {
  const el = asElement(target);
  if (!el) return false;
  if (el.closest("input, textarea, select, [contenteditable=''], [contenteditable='true'], [role='textbox'], [role='combobox'], [role='searchbox']")) {
    return true;
  }
  return (el as HTMLElement).isContentEditable === true;
}

/** Elements that use Space themselves (activation). */
function usesSpace(el: Element | null): boolean {
  return Boolean(
    el?.closest(
      "button, a[href], summary, [role='button'], [role='checkbox'], [role='switch'], [role='menuitem'], [role='menuitemcheckbox'], [role='menuitemradio'], [role='option'], [role='tab'], [role='radio'], [role='link']",
    ),
  );
}

/** Elements that use the arrow keys themselves (navigation, sliders). */
function usesArrows(el: Element | null): boolean {
  return Boolean(
    el?.closest(
      "[role='slider'], [role='radiogroup'], [role='tablist'], [role='menu'], [role='menubar'], [role='listbox'], [role='tree'], [role='grid'], [data-arrow-nav]",
    ),
  );
}

/**
 * Maps a keydown to a player action, or null when the key belongs to
 * something else (a text field, a focused control, a modifier shortcut).
 *
 * Space: play/pause · ←/→: seek ∓5s · Shift+←/→: previous/next · M: mute
 */
export function resolveShortcut(event: KeyInput): ShortcutAction | null {
  if (event.ctrlKey || event.metaKey || event.altKey) return null;
  if (isTypingTarget(event.target)) return null;
  const el = asElement(event.target);

  switch (event.key) {
    case " ":
    case "Spacebar":
      if (event.repeat || usesSpace(el)) return null;
      return { type: "toggle" };
    case "ArrowLeft":
      if (usesArrows(el)) return null;
      return event.shiftKey ? { type: "previous" } : { type: "seek", delta: -SEEK_STEP_SECONDS };
    case "ArrowRight":
      if (usesArrows(el)) return null;
      return event.shiftKey ? { type: "next" } : { type: "seek", delta: SEEK_STEP_SECONDS };
    case "m":
    case "M":
      if (event.repeat) return null;
      return { type: "mute" };
    default:
      return null;
  }
}
