import { create } from "zustand";

export interface EqDialogSong {
  trackId: string;
  title: string;
}

interface EqDialogState {
  open: boolean;
  /** The song whose own EQ the dialog opens on (null: the default EQ, with the playing song a tab away). */
  song: EqDialogSong | null;
  show: (song?: EqDialogSong | null) => void;
  close: () => void;
}

/** One app-wide equalizer dialog, opened from the player's sound menu and from songs' menus. */
export const useEqDialogStore = create<EqDialogState>()((set) => ({
  open: false,
  song: null,
  show: (song = null) => set({ open: true, song }),
  close: () => set({ open: false }),
}));
