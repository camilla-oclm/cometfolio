import { useEffect, useState } from "react";

import { api, ClaudeStatus, DataStatus, downloadBackup } from "../api/client";
import { fmtStamp, parseServerDate } from "../format";
import { metersRow } from "./PlanMeters";
import { ErrorNote, Field, Hint, Spinner } from "./ui";
import PhoneFold from "./PhoneFold";

export type SystemRow = { label: string; value: string; warn?: boolean };

/** "125.4 MB" — a file size in decimal units, as the OS file dialogs read. */
export function fmtBytes(n: number): string {
  if (n < 1000) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n;
  let unit = "B";
  for (const u of units) {
    v /= 1000;
    unit = u;
    if (v < 1000) break;
  }
  return `${v < 10 || unit !== "KB" ? v.toFixed(1) : Math.round(v)} ${unit}`.replace(".0 ", " ");
}

/** A bare server day (YYYY-MM-DD) as the viewer's local day: "15 Nov", with
 * the year when it is not this year. Parsed at local midnight, as the call
 * registry's days are, so it never slips a day west of UTC. */
function fmtServerDay(iso: string): string {
  const d = new Date(iso + "T00:00:00");
  return d.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    ...(d.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }),
  });
}

/** The deployed version: "abc1234 · Sat 14 Nov, 11:00", "dev" on a checkout. */
function fmtVersion(version: string): string {
  const [commit, when] = version.split(" ");
  if (!when || Number.isNaN(parseServerDate(when).getTime())) return version;
  return `${commit} · ${fmtStamp(when)}`;
}

const stamp = (iso: string | null) => (iso ? fmtStamp(iso) : "never");

/** The daily read of dividends and splits from Yahoo (stage 9): when it last
 * got an answer, and how many holdings it could not read last time. */
function dividendCheckRow(s: DataStatus): SystemRow {
  const failed = s.dividend_check_failed ?? [];
  const when = stamp(s.last_dividend_check ?? null);
  if (failed.length === 0) return { label: "Last dividend check", value: when };
  return {
    label: "Last dividend check",
    value: `${when} · couldn't read ${failed.join(", ")}`,
    warn: true,
  };
}

/** The System card's rows from /api/status and the Settings page's Claude
 * status call (shared with the AI card, so reading this card starts no
 * extra CLI on the server). */
export function systemRows(
  s: DataStatus,
  claude: ClaudeStatus | null,
  pauseWhenUnreadable: boolean
): SystemRow[] {
  const meters = metersRow(claude, pauseWhenUnreadable);
  return [
    { label: "Version", value: fmtVersion(s.version) },
    { label: "Up since", value: stamp(s.started_at) },
    { label: "Last price refresh", value: stamp(s.last_background_refresh) },
    { label: "Last alert check", value: stamp(s.last_alert_check) },
    {
      label: "Last backup",
      value: s.last_backup
        ? fmtServerDay(s.last_backup) +
          (s.last_backup_bytes != null ? ` · ${fmtBytes(s.last_backup_bytes)}` : "")
        : "none",
    },
    { label: "Last snapshot", value: s.last_snapshot ? fmtServerDay(s.last_snapshot) : "none" },
    dividendCheckRow(s),
    { label: "Macro calendar ends", value: fmtServerDay(s.macro_calendar_ends) },
    { label: "Plan meters", value: meters.text, warn: meters.warn },
    s.alert_push_error
      ? { label: "Last Discord push", value: `Failed: ${s.alert_push_error}`, warn: true }
      : { label: "Last Discord push", value: stamp(s.last_alert_push) },
    { label: "Price store", value: `${s.price_store_rows.toLocaleString()} rows` },
  ];
}

/** The card itself, given its rows (pure, for the tests). */
export function SystemCardView({
  rows,
  downloading,
  onDownload,
  note = null,
  error = null,
}: {
  rows: SystemRow[];
  downloading: boolean;
  onDownload: () => void;
  note?: string | null;
  error?: string | null;
}) {
  return (
    <PhoneFold keep="settings.system" title="System">
      <Hint label="what this shows">
        The server as it stands: the deployed version, when it started, the background jobs&apos;
        last runs (prices and alerts every 15 minutes; the snapshot, the backup and the read of each
        holding&apos;s dividends and splits once a day),
        whether the plan meters can be read, the last Discord push and the size of the local price
        store. Download backup saves a fresh copy of the whole database (every figure, plus the
        stored key and webhook): keep it somewhere private.
      </Hint>
      <div className="kv-grid" style={{ marginTop: 10 }}>
        {rows.map((r) => (
          <Field key={r.label} label={r.label}>
            <span style={r.warn ? { color: "var(--amber)" } : undefined}>{r.value}</span>
          </Field>
        ))}
      </div>
      <div className="form-row" style={{ marginTop: 14 }}>
        <button type="button" disabled={downloading} onClick={onDownload}>
          {downloading ? "Preparing backup…" : "Download backup"}
        </button>
      </div>
      <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
        To put a backup back, run cometfolio restore with the file&apos;s name in a terminal on the
        computer that runs the app. (Deployed by hand? See deploy/README.md.)
      </div>
      {error && <ErrorNote message={error} />}
      {note && (
        <div className="muted" role="status" style={{ fontSize: 12, marginTop: 8 }}>
          {note}
        </div>
      )}
    </PhoneFold>
  );
}

/** Save a blob under `filename` through a temporary link. */
function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Revoked later: some browsers still read the URL after click() returns.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** The Settings page's System card: read-only server facts from
 * /api/status, and the Download backup button. */
export default function SystemCard({
  claude,
  claudeError,
  pauseWhenUnreadable,
}: {
  claude: ClaudeStatus | null;
  claudeError: string | null;
  pauseWhenUnreadable: boolean;
}) {
  const [status, setStatus] = useState<DataStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .dataStatus()
      .then(setStatus)
      .catch((e: Error) => setLoadError(e.message));
  }, []);

  async function download() {
    setDownloading(true);
    setNote(null);
    setError(null);
    try {
      const { blob, filename } = await downloadBackup();
      saveBlob(blob, filename);
      setNote(`Saved ${filename} (${fmtBytes(blob.size)}).`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDownloading(false);
    }
  }

  if (loadError) {
    return (
      <div className="panel mt">
        <h3>System</h3>
        <ErrorNote message={loadError} />
      </div>
    );
  }
  if (!status) {
    return (
      <div className="panel mt">
        <h3>System</h3>
        <Spinner label="Reading the server's status…" />
      </div>
    );
  }
  const rows = systemRows(status, claude, pauseWhenUnreadable).map((r) =>
    r.label === "Plan meters" && claudeError && !claude
      ? { ...r, value: `Couldn't check: ${claudeError}`, warn: true }
      : r
  );
  return (
    <SystemCardView
      rows={rows}
      downloading={downloading}
      onDownload={download}
      note={note}
      error={error}
    />
  );
}
