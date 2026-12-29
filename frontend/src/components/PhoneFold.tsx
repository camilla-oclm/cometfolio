import { ReactNode, useEffect, useId, useRef, useState } from "react";
import { browserStorage } from "../columnChoice";
import { readFold, saveFold } from "../foldMemory";
import { holdAtTop } from "../holdAtTop";
import usePhone from "../hooks/usePhone";

/** A panel that folds behind its own heading. On a phone always; on a desktop
 * only with `keep`, a name under which this browser remembers whether the
 * reader left it open (without it the desktop shows a plain panel). Once
 * opened the body stays mounted, so a half-typed form survives a fold and a
 * rotation; before that nothing is drawn (a chart cannot size itself in a
 * hidden box). `note` is a short state beside the title, shown while it can
 * fold ("On", "10 a month"); `aside` is what a plain panel shows at the right
 * of the heading and a folding one at the top of the body; `open` starts it
 * unfolded until the reader has said otherwise; `jump` is for a link that
 * leads to this panel: it opens and comes to the top of the window (not
 * remembered, the reader did not unfold it). */
export default function PhoneFold({
  title,
  note,
  aside,
  open = false,
  keep,
  className = "",
  jump = false,
  children,
}: {
  title: ReactNode;
  note?: ReactNode;
  aside?: ReactNode;
  open?: boolean;
  keep?: string;
  className?: string;
  jump?: boolean;
  children: ReactNode;
}) {
  const phone = usePhone();
  const folds = phone || keep !== undefined;
  const id = useId();
  // null = not touched yet: `open` decides, also when it changes once the
  // data has arrived.
  const [picked, setPicked] = useState<boolean | null>(() =>
    keep === undefined ? null : readFold(browserStorage(), keep),
  );
  const shown = !folds || (picked ?? open);
  const [seen, setSeen] = useState(shown);
  if (shown && !seen) setSeen(true);

  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!jump || !panel.current) return;
    setPicked(true);
    return holdAtTop(panel.current);
  }, [jump]);

  const toggle = () => {
    setPicked(!shown);
    if (keep !== undefined) saveFold(browserStorage(), keep, !shown);
  };

  const heading = (
    <h3>
      {folds ? (
        <button
          type="button"
          className="phone-fold-btn"
          aria-expanded={shown}
          aria-controls={id}
          onClick={toggle}
        >
          <span className="phone-fold-title">{title}</span>
          {note != null && <span className="phone-fold-note">{note}</span>}
        </button>
      ) : (
        title
      )}
    </h3>
  );
  return (
    <div ref={panel} className={`panel mt phone-fold${folds ? " folds" : ""} ${className}`.trim()}>
      {aside && !folds ? (
        <div className="row-split">
          {heading}
          {aside}
        </div>
      ) : (
        heading
      )}
      <div id={id} className="phone-fold-body" hidden={!shown}>
        {folds && aside && <div className="phone-fold-aside">{aside}</div>}
        {(shown || seen) && children}
      </div>
    </div>
  );
}
