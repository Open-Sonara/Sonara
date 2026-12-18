/** Sonara Insights (Phase 43), W5: hands a file that is in memory to the browser to save. Not desktop-synced. */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  // Firefox starts the download after the click: the address has to last that long.
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function saveJson(value: unknown, name: string): void {
  saveBlob(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }), name);
}
