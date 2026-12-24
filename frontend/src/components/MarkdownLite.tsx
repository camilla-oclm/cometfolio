import { ReactNode } from "react";

// Lightweight, safe markdown for LLM-written reports and briefs: headings,
// lists, tables, blockquotes, and inline bold / italic / code. Built as React
// elements (never raw HTML), so model output can't inject markup.

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  // Try ***bold-italic*** before **bold** so the triple form isn't left with
  // stray '*' that corrupt the rest of the line's emphasis.
  const re = /\*\*\*([^*]+)\*\*\*|\*\*([^*]+)\*\*|`([^`]+)`|\*([^*\n]+)\*/g;
  let last = 0;
  let k = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) out.push(<strong key={k++}><em>{m[1]}</em></strong>);
    else if (m[2] !== undefined) out.push(<strong key={k++}>{m[2]}</strong>);
    else if (m[3] !== undefined) out.push(<code key={k++}>{m[3]}</code>);
    else out.push(<em key={k++}>{m[4]}</em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function splitRow(line: string): string[] {
  return line
    .replace(/^\s*\|/, "")
    .replace(/\|\s*$/, "")
    .split("|")
    .map((c) => c.trim());
}

// Lines that start a non-paragraph block (so a paragraph run stops at them).
const SPECIAL = /^(#{1,6}\s|\s*[-*]\s|\s*\d+\.\s|\s*>\s?)/;

export default function MarkdownLite({
  text,
  breakLines = false,
}: {
  text: string;
  // Render each plain line as its own paragraph instead of soft-wrapping a
  // run of lines into one. For line-structured surfaces (the bottom line's
  // one-call-per-line contract, the review's verdict lines) where joining
  // produces an unreadable wall.
  breakLines?: boolean;
}) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let k = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }

    // Horizontal rule: a line of only ---, ***, or ___ (3+). Checked before the
    // table branch so a bare --- divider isn't mistaken for a table separator.
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      blocks.push(<hr key={k++} />);
      i++;
      continue;
    }

    // Heading: # … ###### -> h2 … h5 (one step down, so ## is the main section).
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      const Tag = `h${Math.min(h[1].length + 1, 5)}` as keyof JSX.IntrinsicElements;
      blocks.push(<Tag key={k++}>{inline(h[2].trim())}</Tag>);
      i++;
      continue;
    }

    // Table: a cells row followed by a |---|--- separator line.
    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      lines[i + 1].includes("|") && // a real separator has pipes; a bare --- is an hr
      lines[i + 1].includes("-") &&
      /^[\s|:-]+$/.test(lines[i + 1])
    ) {
      const header = splitRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitRow(lines[i]));
        i++;
      }
      blocks.push(
        <div className="table-wrap" key={k++}>
          <table>
            <thead>
              <tr>
                {header.map((c, j) => (
                  <th key={j}>{inline(c)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {r.map((c, j) => (
                    <td key={j}>{inline(c)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Unordered list.
    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul key={k++}>
          {items.map((it, j) => (
            <li key={j}>{inline(it)}</li>
          ))}
        </ul>
      );
      continue;
    }

    // Ordered list.
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol key={k++}>
          {items.map((it, j) => (
            <li key={j}>{inline(it)}</li>
          ))}
        </ol>
      );
      continue;
    }

    // Blockquote.
    if (/^\s*>\s?/.test(line)) {
      const quote: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quote.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      blocks.push(<blockquote key={k++}>{inline(quote.join(" "))}</blockquote>);
      continue;
    }

    // Paragraph: consecutive plain lines (soft-wrapped into one).
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !SPECIAL.test(lines[i]) &&
      !lines[i].includes("|")
    ) {
      para.push(lines[i]);
      i++;
    }
    if (para.length) {
      if (breakLines) {
        for (const ln of para) blocks.push(<p key={k++}>{inline(ln)}</p>);
      } else {
        blocks.push(<p key={k++}>{inline(para.join(" "))}</p>);
      }
    } else {
      // A lone line with a stray "|" that isn't a real table.
      blocks.push(<p key={k++}>{inline(line)}</p>);
      i++;
    }
  }

  return <div className="md">{blocks}</div>;
}
