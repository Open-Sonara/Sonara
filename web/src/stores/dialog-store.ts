import { create } from "zustand";
import type { Playlist } from "@/lib/api/types";
import type { AddPayload } from "@/lib/library/use-playlists";

/** What a new playlist should start with (from "Add to playlist → New playlist…"). */
export interface PlaylistSeed {
  trackIds?: string[];
  albumId?: string;
  artistId?: string;
  label?: string;
}

type Dialog =
  | { kind: "create-playlist"; folderId: string | null; seed: PlaylistSeed | null }
  | { kind: "create-folder"; parentId: string | null }
  | { kind: "rename-folder"; id: string; name: string }
  | { kind: "delete-folder"; id: string; name: string }
  | { kind: "delete-playlist"; id: string; name: string; navigateAway: boolean }
  | { kind: "edit-playlist"; playlist: Playlist }
  | { kind: "share-playlist"; playlist: Playlist }
  /** Narrow screens: "Add to playlist" opens as a dialog instead of a submenu that wouldn't fit. */
  | { kind: "add-to-playlist"; payload: AddPayload; label?: string };

interface DialogState {
  dialog: Dialog | null;
  open: (dialog: Dialog) => void;
  close: () => void;
}

/** One app-wide slot for playlist/folder dialogs, opened from menus anywhere. */
export const useDialogStore = create<DialogState>()((set) => ({
  dialog: null,
  open: (dialog) => set({ dialog }),
  close: () => set({ dialog: null }),
}));
