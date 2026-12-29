import { ReactNode, RefObject, useEffect, useRef } from "react";

/** A panel whose body folds behind its header — native <details>, so no
 * state to manage and keyboard/AT behavior come free. Input widgets (add
 * forms, importers) ship collapsed by default so pages open at the data.
 * `openWhen` imperatively opens it when a flow needs the body visible
 * (e.g. tapping Edit on a transaction row must reveal the form). */
export default function CollapsePanel({
  title,
  children,
  defaultOpen = false,
  openWhen = false,
  className = "",
  style,
  actions,
  panelRef,
}: {
  title: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  openWhen?: boolean;
  className?: string;
  style?: React.CSSProperties;
  /** Controls that stay usable in the collapsed header (e.g. the One
   * Button's 1×/3× + Run). Clicks on them must not toggle the panel. */
  actions?: ReactNode;
  /** For a caller that measures the panel. */
  panelRef?: RefObject<HTMLDetailsElement>;
}) {
  const own = useRef<HTMLDetailsElement>(null);
  const ref = panelRef ?? own;
  useEffect(() => {
    if (openWhen && ref.current) ref.current.open = true;
  }, [openWhen, ref]);
  return (
    <details
      ref={ref}
      className={`panel collapse-panel ${className}`.trim()}
      style={style}
      open={defaultOpen || undefined}
    >
      <summary>
        <span className="collapse-title">{title}</span>
        <span className="collapse-right">
          {actions && (
            <span
              className="collapse-actions"
              onClick={(e) => e.stopPropagation()}
            >
              {actions}
            </span>
          )}
          <span className="collapse-chevron" aria-hidden>
            ▸
          </span>
        </span>
      </summary>
      <div className="collapse-body">{children}</div>
    </details>
  );
}
