"use client";

import type { FieldControlProps } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { PlaylistFolder } from "@/lib/api/types";
import { orderedFolders, type FolderChoice } from "@/lib/playlists/folders";
import { cn } from "@/lib/utils";

const encode = (choice: FolderChoice) => (choice.kind === "existing" ? `folder:${choice.id}` : choice.kind);

/**
 * Chooses where new playlists go: the top level, one of your folders, a new folder (made with the first playlist
 * that goes in it) or, with `allowAuto`, a folder per playlist guessed from its name.
 */
export function FolderPicker({
  value,
  onChange,
  folders,
  allowAuto = false,
  className,
  ...control
}: Partial<FieldControlProps> & {
  value: FolderChoice;
  onChange: (choice: FolderChoice) => void;
  folders: PlaylistFolder[];
  allowAuto?: boolean;
  className?: string;
}) {
  const ordered = orderedFolders(folders);
  return (
    <div className={cn("grid gap-2", className)}>
      <Select
        value={encode(value)}
        onValueChange={(v) => {
          if (v === "none" || v === "auto") onChange({ kind: v });
          else if (v === "new") onChange({ kind: "new", name: value.kind === "new" ? value.name : "" });
          else onChange({ kind: "existing", id: v.slice("folder:".length) });
        }}
      >
        <SelectTrigger className="w-full min-w-0" data-testid="folder-picker" {...control}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">No folder</SelectItem>
          {allowAuto && <SelectItem value="auto">By playlist name (December 2026 Playlist → 2026 Playlist)</SelectItem>}
          <SelectItem value="new">New folder…</SelectItem>
          {ordered.length > 0 && <SelectSeparator />}
          {ordered.map((folder) => (
            <SelectItem key={folder.id} value={`folder:${folder.id}`}>
              <span style={{ paddingInlineStart: `${folder.depth * 0.75}rem` }}>{folder.name}</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {value.kind === "new" && (
        <Input
          aria-label="New folder name"
          placeholder="Folder name"
          maxLength={100}
          value={value.name}
          onChange={(e) => onChange({ kind: "new", name: e.target.value })}
        />
      )}
    </div>
  );
}
