import { Component, ErrorInfo, ReactNode } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/** Last-resort catch for render-time exceptions (e.g. a shape surprise in
 * Yahoo/LLM-fed data). Without a boundary React unmounts the entire SPA to a
 * blank page; with it the crash degrades to a styled fallback with a reload
 * button. Self-contained and dependency-free — inline styles use the app's
 * CSS variables with hard-coded fallbacks so it renders sanely even if the
 * stylesheet itself is what broke. */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Single-user app, no telemetry — the console is the log.
    console.error("ErrorBoundary caught a render error:", error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      const message = this.state.error.message || String(this.state.error);
      return (
        <div
          style={{
            maxWidth: 560,
            margin: "18vh auto 0",
            padding: "0 20px",
            textAlign: "center",
            color: "var(--text, #e6edf3)",
            fontFamily:
              "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
          }}
        >
          <div style={{ fontSize: 40, marginBottom: 12 }}>⚠️</div>
          <h1 style={{ fontSize: 20, margin: "0 0 8px" }}>
            Something went wrong rendering this view
          </h1>
          <p
            style={{
              color: "var(--muted, #8b949e)",
              fontSize: 14,
              margin: "0 0 18px",
            }}
          >
            The rest of your data is fine — reloading usually clears it.
          </p>
          <button
            onClick={() => window.location.reload()}
            style={{
              padding: "8px 18px",
              fontSize: 14,
              borderRadius: 8,
              border: "1px solid var(--border, #2a3140)",
              background: "var(--panel-2, #1c2330)",
              color: "var(--text, #e6edf3)",
              cursor: "pointer",
            }}
          >
            ↻ Reload
          </button>
          <pre
            style={{
              marginTop: 22,
              padding: "10px 14px",
              textAlign: "left",
              fontSize: 12,
              lineHeight: 1.5,
              color: "var(--muted, #8b949e)",
              background: "var(--panel, #161b22)",
              border: "1px solid var(--border, #2a3140)",
              borderRadius: 8,
              overflowX: "auto",
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
            }}
          >
            {message}
          </pre>
        </div>
      );
    }
    return this.props.children;
  }
}
