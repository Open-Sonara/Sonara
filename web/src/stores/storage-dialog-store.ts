import { create } from "zustand";
import type { Selection } from "@/lib/storage/types";

/** "Move to storage…" (a migration) or "Copy to storage…" (a replication) for what a menu was opened on. */
export interface StorageJobDialog {
  kind: "migration" | "replication";
  selection: Selection;
  /** What it's about, for the dialog's description: a title, a name or "3 tracks". */
  label: string;
}

interface StorageDialogState {
  dialog: StorageJobDialog | null;
  open: (dialog: StorageJobDialog) => void;
  close: () => void;
}

/** Phase 31: one app-wide slot for the storage dialogs, opened from track, album, artist and playlist menus. */
export const useStorageDialogStore = create<StorageDialogState>()((set) => ({
  dialog: null,
  open: (dialog) => set({ dialog }),
  close: () => set({ dialog: null }),
}));
