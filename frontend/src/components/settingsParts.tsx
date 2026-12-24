import { FormEvent, useState } from "react";
import { api, Settings, SettingsUpdate } from "../api/client";
import { ErrorNote, Field } from "./ui";

/* What the Settings page and the welcome page share. */

/** Per-card save helper: PUTs a partial update, reports state back up. */
export function useSave(onSaved: (s: Settings) => void) {
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save(patch: SettingsUpdate, doneNote = "Saved ✓") {
    setSaving(true);
    setError(null);
    setNote(null);
    try {
      onSaved(await api.updateSettings(patch));
      setNote(doneNote);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return { save, saving, note, error };
}

export function CardStatus({ note, error }: { note: string | null; error: string | null }) {
  return (
    <>
      {error && <ErrorNote message={error} />}
      {note && (
        <div className="muted" role="status" style={{ fontSize: 12, marginTop: 8 }}>
          {note}
        </div>
      )}
    </>
  );
}

/** The Alpha Vantage key: typed once, never shown again. */
export function AlphaVantageForm({
  settings,
  onSaved,
}: {
  settings: Settings;
  onSaved: (s: Settings) => void;
}) {
  const [key, setKey] = useState("");
  const { save, saving, note, error } = useSave(onSaved);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!key.trim()) return;
    await save({ alphavantage_api_key: key.trim() });
    setKey("");
  }

  return (
    <>
      <form onSubmit={submit}>
        <div className="form-row">
          <Field label={<>API key {settings.alphavantage_configured ? "(configured)" : "(not set)"}</>} style={{ flex: 1, minWidth: 220 }}>
            <input
              type="password"
              autoComplete="off"
              placeholder={
                settings.alphavantage_configured
                  ? "Configured — paste a new key to replace"
                  : "Paste your Alpha Vantage API key"
              }
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </Field>
          <button type="submit" disabled={saving || !key.trim()}>
            {saving ? "Saving…" : "Save"}
          </button>
          {settings.alphavantage_configured && (
            <button
              type="button"
              className="danger"
              disabled={saving}
              title="Forget the stored API key (the cached calendar stays until it goes stale)"
              onClick={() => save({ alphavantage_api_key: "" }, "Key cleared.")}
            >
              Clear key
            </button>
          )}
        </div>
      </form>
      <CardStatus note={note} error={error} />
    </>
  );
}
