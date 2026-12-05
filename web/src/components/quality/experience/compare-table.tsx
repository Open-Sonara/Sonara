"use client";

/**
 * Sonara Quality (Phase 36), QX: the comparison's fifteen dimensions (§52.32) side by side. Every value says whether
 * it was measured, claimed (tags, headers, a provider) or estimated. From 640 px it's a table, one column per asset;
 * on a phone each dimension is a card listing the assets, so nothing scrolls sideways at 360 px.
 */
import type { ReactNode } from "react";
import { ToneBadge } from "@/components/ui/tone-badge";
import { assetLetter, assetSummary, type CompareAsset, type CompareDimension, COMPLIANCE_LABELS, formatDb, TIER_KIND_LABELS } from "@/lib/quality/experience";
import type { Provenance, QualityFact } from "@/lib/quality/types";
import { formatBytes, formatDate, formatDuration } from "@/lib/utils/format";
import { useMediaQuery } from "@/lib/utils/use-media-query";

const PROVENANCE: Record<Provenance, string | null> = { measured: "measured", claimed: "claimed", estimated: "estimated", unknown: null };

/** A value with where it came from ("claimed", "measured", "estimated"), or "Unknown". */
function Fact<T>({ fact, format }: { fact: QualityFact<T>; format?: (value: T) => string }) {
  if (fact.value === null || fact.value === undefined) return <span className="text-muted-foreground">Unknown</span>;
  const label = PROVENANCE[fact.provenance];
  return (
    <span>
      {format ? format(fact.value) : String(fact.value)}
      {label && <span className="ml-1 text-xs text-muted-foreground">({label})</span>}
    </span>
  );
}

function Lines({ children }: { children: ReactNode }) {
  return <div className="grid gap-0.5">{children}</div>;
}

const khz = (hz: number) => `${(hz / 1000).toFixed(hz % 1000 === 0 ? 0 : 1)} kHz`;
const yesNo = (v: boolean) => (v ? "Yes" : "No");

const AUTHENTICITY: Record<string, string> = {
  no_indicators: "No signs of a lossy origin",
  possible_lossy_origin: "Possibly from a lossy source",
  likely_lossy_origin: "Likely from a lossy source",
  confirmed_by_source: "Confirmed by its source",
  not_assessable: "Can’t be assessed",
};
const INTEGRITY: Record<string, string> = { unknown: "Not checked yet", ok: "Intact", warnings: "Intact, with warnings", failed: "Failed", unavailable: "Couldn’t be read" };
const COPY_KIND: Record<string, string> = { library: "Library", primary: "Primary copy", secondary: "Second copy", backup: "Backup", replica: "Replica", archive: "Archive" };

function mastering(a: CompareAsset): ReactNode {
  const m = a.mastering;
  const pinned = m.pinned ? <span className="text-xs text-muted-foreground">Pinned: {m.pinned}</span> : null;
  let text: ReactNode;
  if (m.state === "reference") text = "The reference";
  else if (m.state === "similar") text = "Mastered like the reference";
  else if (m.state === "different")
    text = (
      <>
        Possibly a different mastering
        <span className="block text-xs text-muted-foreground">
          {[m.loudness_lu ? `${m.loudness_lu} LU loudness` : null, m.range_lu ? `${m.range_lu} LU range` : null, m.peak_db ? `${m.peak_db} dB peak` : null].filter(Boolean).join(" · ")} apart (a hint, not proof)
        </span>
      </>
    );
  else text = <span className="text-muted-foreground">Not enough measurements</span>;
  return (
    <Lines>
      <span>{text}</span>
      {pinned}
    </Lines>
  );
}

/** The rows: one per dimension, each rendering one asset's cell. */
export const ROWS: { dimension: CompareDimension; label: string; cell: (a: CompareAsset) => ReactNode }[] = [
  {
    dimension: "identity",
    label: "Recording",
    cell: (a) => (
      <Lines>
        <span className="font-medium">{a.identity.title}</span>
        <span className="text-xs text-muted-foreground">{[a.identity.artists.join(", "), a.identity.album].filter(Boolean).join(" · ")}</span>
        {a.identity.version_types.length > 0 && <span className="text-xs">{a.identity.version_types.map((v) => v.name).join(", ")}</span>}
        {!a.identity.same_recording && <span className="text-xs text-muted-foreground">Another recording than A</span>}
      </Lines>
    ),
  },
  { dimension: "mastering", label: "Mastering", cell: mastering },
  {
    dimension: "codec",
    label: "Codec",
    cell: (a) => (
      <Lines>
        <span>
          <Fact fact={a.codec.codec} format={(c) => c.toUpperCase()} />
          {a.codec.codec_profile.value && <span className="text-xs text-muted-foreground"> · {a.codec.codec_profile.value}</span>}
        </span>
        <span className="text-xs">
          Lossless: <Fact fact={a.codec.lossless} format={yesNo} />
          {a.codec.verified_lossless && (
            <ToneBadge tone="good" className="ml-1">
              Verified lossless
            </ToneBadge>
          )}
        </span>
        {a.codec.encoder.value && (
          <span className="text-xs">
            Encoder: <Fact fact={a.codec.encoder} />
          </span>
        )}
      </Lines>
    ),
  },
  {
    dimension: "bitrate",
    label: "Bitrate",
    cell: (a) => (
      <span>
        <Fact fact={a.bitrate.bitrate_kbps} format={(v) => `${v} kbps`} />
        {a.bitrate.bitrate_mode.value && a.bitrate.bitrate_mode.value !== "unknown" && <span className="text-xs text-muted-foreground"> · {a.bitrate.bitrate_mode.value.toUpperCase()}</span>}
      </span>
    ),
  },
  { dimension: "sample_rate", label: "Sample rate", cell: (a) => <Fact fact={a.sample_rate.sample_rate_hz} format={khz} /> },
  {
    dimension: "bit_depth",
    label: "Bit depth",
    cell: (a) => (
      <Lines>
        <Fact fact={a.bit_depth.bit_depth} format={(v) => `${v}-bit`} />
        {a.bit_depth.effective_bit_depth.value !== null && a.bit_depth.effective_bit_depth.value !== a.bit_depth.bit_depth.value && (
          <span className="text-xs">
            Bits in use: <Fact fact={a.bit_depth.effective_bit_depth} format={(v) => `${v}`} />
          </span>
        )}
      </Lines>
    ),
  },
  {
    dimension: "channel_layout",
    label: "Channels",
    cell: (a) => (
      <span>
        <Fact fact={a.channel_layout.channels} />
        {a.channel_layout.channel_layout.value && <span className="text-xs text-muted-foreground"> · {a.channel_layout.channel_layout.value}</span>}
      </span>
    ),
  },
  {
    dimension: "duration",
    label: "Duration",
    cell: (a) => (
      <Lines>
        <Fact fact={a.duration.duration_ms} format={(ms) => formatDuration(ms / 1000)} />
        {a.duration.leading_silence_ms !== null && <span className="text-xs text-muted-foreground">{(a.duration.leading_silence_ms / 1000).toFixed(2)} s of silence first (measured)</span>}
      </Lines>
    ),
  },
  { dimension: "size", label: "File size", cell: (a) => <Fact fact={a.size.size_bytes} format={(b) => formatBytes(b)} /> },
  {
    dimension: "provenance",
    label: "Source",
    cell: (a) => (
      <Lines>
        <span>{a.provenance.source ? a.provenance.source : <span className="text-muted-foreground">Unknown source</span>}</span>
        <span className="text-xs text-muted-foreground">{a.provenance.acquired_at ? `Acquired ${formatDate(a.provenance.acquired_at)}` : a.provenance.added_at ? `Added ${formatDate(a.provenance.added_at)}` : null}</span>
        <span className="text-xs">
          <Fact fact={a.provenance.authenticity} format={(v) => AUTHENTICITY[v] ?? v} />
        </span>
        {!a.provenance.analysis_current && <span className="text-xs text-muted-foreground">No current analysis of these bytes</span>}
      </Lines>
    ),
  },
  {
    dimension: "integrity",
    label: "Integrity",
    cell: (a) =>
      !a.integrity.available && a.integrity.status === "unknown" ? (
        <span className="text-muted-foreground">Integrity checks aren’t available on this server yet</span>
      ) : (
        <Lines>
          <span>{INTEGRITY[a.integrity.status] ?? a.integrity.status}</span>
          {a.integrity.checked_at && (
            <span className="text-xs text-muted-foreground">
              {a.integrity.level ? `${a.integrity.level.replace(/_/g, " ")}, ` : ""}
              {formatDate(a.integrity.checked_at)}
            </span>
          )}
        </Lines>
      ),
  },
  {
    dimension: "loudness",
    label: "Loudness",
    cell: (a) => (
      <Lines>
        <Fact fact={a.loudness.integrated_lufs} format={(v) => `${v.toFixed(1)} LUFS`} />
        {a.loudness.loudness_range_lu.value !== null && (
          <span className="text-xs">
            Range: <Fact fact={a.loudness.loudness_range_lu} format={(v) => `${v.toFixed(1)} LU`} />
          </span>
        )}
        {a.loudness.true_peak_dbtp.value !== null && (
          <span className="text-xs">
            True peak: <Fact fact={a.loudness.true_peak_dbtp} format={(v) => `${v.toFixed(1)} dBTP`} />
          </span>
        )}
        {a.loudness.integrated_lufs.value === null && a.loudness.level_lufs !== null && <span className="text-xs">{a.loudness.level_lufs.toFixed(1)} LUFS (feature analysis)</span>}
        {a.loudness.gain_db !== null && <span className="text-xs text-muted-foreground">Level-matched: {formatDb(a.loudness.gain_db)}</span>}
      </Lines>
    ),
  },
  {
    dimension: "spectrogram",
    label: "Spectrum",
    cell: (a) => (
      <Lines>
        {a.spectrogram.cutoff_hz.value !== null ? (
          <span>
            Energy up to about <Fact fact={a.spectrogram.cutoff_hz} format={khz} />
          </span>
        ) : (
          <span className="text-muted-foreground">Not measured</span>
        )}
        {a.spectrogram.summary && <span className="text-xs text-muted-foreground">{a.spectrogram.summary}</span>}
      </Lines>
    ),
  },
  {
    dimension: "tier",
    label: "Quality tier",
    cell: (a) =>
      !a.tier.available ? (
        <span className="text-muted-foreground">Quality profiles aren’t available on this server yet</span>
      ) : a.tier.compliance === "no_profile" || !a.tier.profile ? (
        <span className="text-muted-foreground">No quality profile applies</span>
      ) : (
        <Lines>
          <span>{a.tier.tier ? `${a.tier.tier.label} (${TIER_KIND_LABELS[a.tier.tier.kind]})` : "No tier reached"}</span>
          <span className="text-xs text-muted-foreground">
            {COMPLIANCE_LABELS[a.tier.compliance]} · {a.tier.profile.name ?? "A profile"}
            {a.tier.profile.shared ? "" : " (yours)"}
          </span>
          {a.tier.reasons && a.tier.reasons.length > 0 && <span className="text-xs">{a.tier.reasons.join("; ")}</span>}
        </Lines>
      ),
  },
  {
    dimension: "storage",
    label: "Storage",
    cell: (a) =>
      a.storage.copies.length === 0 ? (
        <span className="text-muted-foreground">No copy known</span>
      ) : (
        <ul className="grid gap-0.5">
          {a.storage.copies.map((c, i) => (
            <li key={`${c.kind}-${i}`} className="text-xs">
              <span className="font-medium">{COPY_KIND[c.kind] ?? c.kind}</span>
              {c.location ? ` · ${c.location}` : ""}
              {` · ${c.state}`}
              {c.health && c.health !== "healthy" ? ` · ${c.health}` : ""}
              {c.protected ? " · protected" : ""}
              {c.playback_allowed === false ? " · not for playback" : ""}
            </li>
          ))}
        </ul>
      ),
  },
];

function AssetHeading({ asset, index }: { asset: CompareAsset; index: number }) {
  return (
    <span className="grid gap-0.5">
      <span className="font-semibold">{assetLetter(index)}</span>
      <span className="text-xs font-normal text-muted-foreground">{assetSummary(asset)}</span>
    </span>
  );
}

export function CompareTable({ assets }: { assets: CompareAsset[] }) {
  const wide = useMediaQuery("(min-width: 640px)");
  if (!wide) {
    return (
      <div className="grid gap-2" data-testid="compare-cards">
        {ROWS.map((row) => (
          <section key={row.dimension} aria-labelledby={`compare-${row.dimension}`} className="grid gap-2 rounded-2xl border bg-card p-3" data-dimension={row.dimension}>
            <h3 id={`compare-${row.dimension}`} className="text-sm font-semibold">
              {row.label}
            </h3>
            <dl className="grid gap-2">
              {assets.map((a, i) => (
                <div key={a.audio_file_id} className="grid grid-cols-[1.5rem_1fr] gap-2 text-sm">
                  <dt className="font-semibold">
                    {assetLetter(i)}
                    <span className="sr-only"> ({assetSummary(a)})</span>
                  </dt>
                  <dd className="min-w-0 break-words">{row.cell(a)}</dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
    );
  }
  return (
    <div className="overflow-x-auto rounded-2xl border bg-card" data-testid="compare-table">
      <table className="w-full min-w-[36rem] border-collapse text-sm">
        <caption className="sr-only">The assets side by side, one column each</caption>
        <thead>
          <tr className="border-b">
            <th scope="col" className="sticky left-0 w-32 bg-card p-3 text-left text-xs font-medium text-muted-foreground">
              Dimension
            </th>
            {assets.map((a, i) => (
              <th key={a.audio_file_id} scope="col" className="p-3 text-left align-bottom">
                <AssetHeading asset={a} index={i} />
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {ROWS.map((row) => (
            <tr key={row.dimension} className="border-b last:border-b-0" data-dimension={row.dimension}>
              <th scope="row" className="sticky left-0 bg-card p-3 text-left align-top font-medium">
                {row.label}
              </th>
              {assets.map((a) => (
                <td key={a.audio_file_id} className="min-w-0 p-3 align-top break-words">
                  {row.cell(a)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
