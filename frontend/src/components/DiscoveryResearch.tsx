import { api, Candidate } from "../api/client";
import MarkdownLite from "./MarkdownLite";
import { ErrorNote } from "./ui";

/** A Discovery card's research write-up: loading, loaded or failed. */
export type ResearchState =
  | { status: "loading" }
  | { status: "done"; text: string }
  | { status: "error"; error: string };

/** The research write-ups of the Discovery cards, loaded on demand. The
 * list (GET /api/discovery) leaves them out, being most of its weight: a
 * card's text is fetched the first time it is opened, once, and kept while
 * the page stays open. A failed load waits for an explicit retry instead of
 * refetching each time the card is toggled. */
export class ResearchStore {
  private states = new Map<number, ResearchState>();
  private listeners = new Set<() => void>();
  private version = 0;

  constructor(private fetchText: (id: number) => Promise<string>) {}

  get = (id: number): ResearchState | undefined => this.states.get(id);

  /** Bumped on every change (the snapshot for useSyncExternalStore). */
  getVersion = (): number => this.version;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  /** A card was opened: load its text unless it is loading or loaded; after
   * an error, only when `retry` asks. */
  open = (id: number, retry = false): void => {
    const current = this.states.get(id);
    if (current && (current.status !== "error" || !retry)) return;
    this.set(id, { status: "loading" });
    this.fetchText(id).then(
      (text) => this.set(id, { status: "done", text }),
      (err: Error) => this.set(id, { status: "error", error: err.message })
    );
  };

  private set(id: number, state: ResearchState) {
    this.states.set(id, state);
    this.version += 1;
    this.listeners.forEach((listener) => listener());
  }
}

/** The store the Discovery panel uses: one candidate per request. */
export function createResearchStore(): ResearchStore {
  return new ResearchStore((id) => api.discoveryCandidate(id).then((c) => c.rationale ?? ""));
}

const TAP = { minHeight: 40, padding: "8px 14px" } as const;

/** The "Why" block of a Discovery card. A row that already carries its
 * text (a promoted or dismissed row comes back whole) shows it as is; a
 * list row loads it when the block is first opened. A candidate without a
 * write-up says so, as it always has. */
export function CandidateResearch({
  candidate,
  state,
  onOpen,
  onRetry,
}: {
  candidate: Candidate;
  state: ResearchState | undefined;
  onOpen: () => void;
  onRetry: () => void;
}) {
  const inline = candidate.rationale;
  const researched = candidate.has_rationale ?? Boolean(inline);
  if (!researched) {
    return (
      <div className="muted" style={{ fontSize: 12, marginTop: 4, fontStyle: "italic" }}>
        Unresearched — found by the old funnel; snippet thesis only
      </div>
    );
  }
  let body = null;
  if (inline) body = <MarkdownLite text={inline} />;
  else if (state?.status === "done") body = <MarkdownLite text={state.text} />;
  else if (state?.status === "loading")
    body = (
      <span className="muted" role="status" style={{ fontSize: 12 }}>
        Loading the research…
      </span>
    );
  else if (state?.status === "error")
    body = (
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <ErrorNote message={`Couldn't load the research: ${state.error}`} />
        <button type="button" className="ghost" style={TAP} onClick={onRetry}>
          Retry
        </button>
      </div>
    );
  return (
    <details
      style={{ marginTop: 6 }}
      onToggle={(e) => {
        if (e.currentTarget.open && !inline) onOpen();
      }}
    >
      <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
        Why — chain, numbers, bear case
      </summary>
      <div style={{ fontSize: 13, marginTop: 4 }}>{body}</div>
    </details>
  );
}
