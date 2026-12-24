import { ReactNode, useId, useState } from "react";
import usePhone from "../hooks/usePhone";

/** A panel that folds on a phone and is a plain panel on a desktop. Once
 * opened the body stays mounted, so a half-typed form survives a fold and a
 * rotation; before that nothing is drawn (a chart cannot size itself in a
 * hidden box). `note` is a short state beside the title, phone only ("On",
 * "10 a month"); `aside` is what a desktop shows at the right of the heading
 * and a phone at the top of the body; `open` starts it unfolded. */
export default function PhoneFold({
  title,
  note,
  aside,
  open = false,
  className = "",
  children,
}: {
  title: ReactNode;
  note?: ReactNode;
  aside?: ReactNode;
  open?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const phone = usePhone();
  const id = useId();
  // null = not touched yet: `open` decides, also when it changes once the
  // data has arrived.
  const [picked, setPicked] = useState<boolean | null>(null);
  const shown = !phone || (picked ?? open);
  const [seen, setSeen] = useState(shown);
  if (shown && !seen) setSeen(true);

  const heading = (
    <h3>
      {phone ? (
        <button
          type="button"
          className="phone-fold-btn"
          aria-expanded={shown}
          aria-controls={id}
          onClick={() => setPicked(!shown)}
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
    <div className={`panel mt phone-fold ${className}`.trim()}>
      {aside && !phone ? (
        <div className="row-split">
          {heading}
          {aside}
        </div>
      ) : (
        heading
      )}
      <div id={id} hidden={!shown}>
        {phone && aside && <div className="phone-fold-aside">{aside}</div>}
        {(shown || seen) && children}
      </div>
    </div>
  );
}
