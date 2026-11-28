import { create } from "zustand";

type MetadataDialog =
  | { kind: "edit-track"; trackId: string; title: string }
  | { kind: "bulk-edit"; trackIds: string[]; onDone?: () => void }
  | { kind: "analysis"; trackId: string; title: string }
  | { kind: "videos"; trackId: string; title: string }
  | { kind: "identifiers"; trackId: string; title: string };

interface MetadataDialogState {
  dialog: MetadataDialog | null;
  open: (dialog: MetadataDialog) => void;
  close: () => void;
}

/** One app-wide slot for the track editor and bulk editor, opened from any track list or menu. */
export const useMetadataDialogStore = create<MetadataDialogState>()((set) => ({
  dialog: null,
  open: (dialog) => set({ dialog }),
  close: () => set({ dialog: null }),
}));
