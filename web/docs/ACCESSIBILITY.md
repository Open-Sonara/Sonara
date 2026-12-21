# Accessibility

Sonara's web app aims for **WCAG 2.2 level AA**. This page says what has been checked, how, and what is known not to work yet. It is not a conformance claim: only what is listed under "What is tested" has been verified.

## What is tested

### Automated (every e2e run)

`e2e/a11y.spec.ts` runs [axe-core](https://github.com/dequelabs/axe-core) (through `@axe-core/playwright`) with the WCAG 2.0, 2.1 and 2.2 A/AA rule sets. It covers four combinations: light and dark themes, each at 1280 px and at 360 px wide. The run fails on any *serious* or *critical* finding; every finding is attached to the Playwright report.

Pages and states covered:

- Signed out: the sign-in page.
- Home, Your Library, an album, an artist, a playlist, search results, statistics, Wrapped, notifications.
- Settings: profile, account, playback, notifications, privacy, devices; administration overview, users, backups, maintenance, single sign-on.
- Dialogs: share a playlist, add a webhook, turn on two-factor sign-in.
- The player while playing: the player bar, the queue and lyrics panels (desktop), and the full-screen player with its lyrics and queue views (both widths).

Issues found by axe and fixed in Phase 10:

| Rule | Where | Fix |
|------|-------|-----|
| `label-content-name-mismatch` (2.5.3) | Account menu button, queue rows, the mini-player's open button, notification items | The visible text is now the start of (or all of) the accessible name. Extra words are visually hidden text, not an `aria-label` that replaces the visible text. |
| `target-size` (2.5.8) | Artist links and the now-playing title link | Links are at least 24 px tall. |
| `scrollable-region-focusable` | Restore commands on the Backups page | The commands wrap instead of scrolling sideways. |

`color-contrast` reported nothing in either theme on the pages above, including muted text and the artwork-tinted page headers.

### By hand

These were checked by hand in Chromium with a keyboard and the browser's accessibility tree. They were not checked with a screen reader on every platform; see the limitations.

- **Keyboard only.** Everything in the player can be reached and used with the keyboard: transport buttons; seek and volume sliders (arrow keys, Home/End); the sound, device and add-to-playlist menus; the lyrics panel (Enter on a line seeks there).
- **Shortcuts.** Space plays or pauses, ←/→ seek, Shift+←/→ change track, M mutes. They are ignored while typing in a field.
- **The Visualizer in the player.** V opens and closes it (where no field or menu has the keys); N and P the next and previous preset, L lyrics over the picture; in immersive also F full screen, I what the picture rests on, ↑/↓ intensity. The keys are listed under "About this picture". Immersive's controls step back after three seconds without movement and never while one of them has the keyboard's focus or a menu is open; Escape closes the strip or side panel first, then immersive. The picture has `role="img"` with the preset and the song as its name; track and preset changes in immersive are announced politely. Reduced motion (the system's or the person's) slows every preset and stops camera shake; the flash limiter keeps large flashes under three a second unless the person switched it off for a device they allowed strong flashing on, and a preset marked with strong flashing asks first.
- **Reordering without dragging.** Playlist entries move with Alt+↑/↓, or with "Move up", "Move down", "Move to top" and "Move to bottom" in each row's menu. Queue rows have up/down buttons.
- **Dialogs and menus.** These are Radix primitives: focus moves into them, stays there, and returns to the control that opened them; Escape closes them.
- **Focus.** It is visible on every interactive element: a 2 px ring in the accent colour.
- **Reduced motion.** With `prefers-reduced-motion: reduce`, transitions and animations are cut to effectively zero, and lyrics auto-scroll jumps instead of scrolling smoothly.
- **Live regions.**
  - Toasts are announced (sonner's polite live region).
  - Track changes are announced politely ("Now playing: Title by Artist"), but not on page load.
  - Live regions also cover lyrics lookups, the sleep timer, offline download progress and the notification count.
- **Forms.** Errors are linked to their fields with `aria-describedby` and marked with `aria-invalid`. Form-level errors use `role="alert"`.
- **Phones (360 px).** No horizontal scrolling on any page in the e2e layout checks. Popovers and dialogs stay on screen.

## Known limitations

- **Drag and drop.** Dragging to reorder works with a mouse only. Touch screens use the row menu ("Move up/down/to top/to bottom"), and keyboards use Alt+arrows.
- **Charts.** On the statistics and Wrapped pages the charts are images to assistive technology: one summary sentence each, with a "Show as a table" disclosure holding every value. The per-bar hover tooltips are mouse-only; the table carries the same information. The charts of Insights ([CHARTS.md](CHARTS.md)) can be read value by value with the arrow keys and by touch; they take the arrow keys through `role="application"`, which hasn't been tried with every screen reader.
- **Screen readers.** These haven't been systematically tested with NVDA, JAWS, VoiceOver and TalkBack. Reports are welcome (below).
- **Synced lyrics.** The active line is marked with `aria-current` but not announced as it changes, on purpose: announcing every line would be noisy.
- **The Wrapped share image** is a picture of text. The text is also given as its accessible description; the downloaded PNG itself carries no text alternative.
- **The setup wizard** isn't part of the automated run, because it only exists on a fresh server. It uses the same form components as the rest of the app.

## Reporting a problem

Open an issue in the Sonara repository with the label **accessibility**. Please include:

- the page;
- what you tried to do;
- what happened;
- your browser, operating system and assistive technology (with versions).

Problems that block a task are treated as bugs, not enhancements.
