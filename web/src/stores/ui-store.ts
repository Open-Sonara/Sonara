import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { safeStorage } from "@/lib/utils/safe-storage";

export type RightPanelTab = "now-playing" | "queue" | "lyrics" | "video" | "details" | "artist" | "related" | "history" | "module";

interface UiState {
  rightPanelOpen: boolean;
  rightPanelTab: RightPanelTab;
  /** `<module id>:<panel id>` when the tab is a module panel. */
  rightPanelModule: string | null;
  fullScreenPlayerOpen: boolean;
  openModulePanel: (key: string) => void;
  openRightPanel: (tab: RightPanelTab) => void;
  closeRightPanel: () => void;
  /** Opens the panel on `tab`, or closes it when it already shows that tab. */
  toggleRightPanel: (tab: RightPanelTab) => void;
  setFullScreenPlayerOpen: (open: boolean) => void;
}

export const useUiStore = create<UiState>()(
  persist(
    (set, get) => ({
      rightPanelOpen: false,
      rightPanelTab: "queue",
      rightPanelModule: null,
      fullScreenPlayerOpen: false,
      openModulePanel: (key) => set({ rightPanelOpen: true, rightPanelTab: "module", rightPanelModule: key }),
      openRightPanel: (tab) => set({ rightPanelOpen: true, rightPanelTab: tab }),
      closeRightPanel: () => set({ rightPanelOpen: false }),
      toggleRightPanel: (tab) => {
        const { rightPanelOpen, rightPanelTab } = get();
        if (rightPanelOpen && rightPanelTab === tab) set({ rightPanelOpen: false });
        else set({ rightPanelOpen: true, rightPanelTab: tab });
      },
      setFullScreenPlayerOpen: (open) => set({ fullScreenPlayerOpen: open }),
    }),
    {
      name: "sonara.ui",
      version: 1,
      storage: createJSONStorage(() => safeStorage),
      skipHydration: true,
      partialize: (s) => ({ rightPanelOpen: s.rightPanelOpen, rightPanelTab: s.rightPanelTab, rightPanelModule: s.rightPanelModule }),
    },
  ),
);
