/** Shareable performance card (the "B" design: sector-level, % first).
 *
 * Two tiers from one skeleton:
 *  - percent: typed against SharePercent ONLY — returns, weights and points;
 *    no absolute amount, share count or currency axis can reach it. That
 *    prop boundary IS the redaction; don't widen it.
 *  - full: adds base-currency amounts (value, period P&L, dividends/fees, best/worst day)
 *    and wears amber "amounts visible" marks.
 *
 * Rendered as pure inline-styled SVG so PNG export is dependency-free:
 * serialize → <img> → canvas at 3x (1080×1350) → blob → Android share
 * sheet (navigator.share) with a download fallback.
 */
import { Ref, useEffect, useRef, useState } from "react";
import { api, ShareCardData, SharePercent, SharePeriod } from "../api/client";
import Icon from "./Icons";
import { currencySymbol } from "../format";
import { ErrorNote, Spinner } from "./ui";

const W = 360;
const H = 450;
const INK = "#e9edf6";
const MUTED = "#97a0b5";
const FAINT = "#667089";
const LIST_INK = "#c6cddd";
const GREEN = "#34c98b";
const RED = "#ef6a62";
const AMBER = "#e0a63f";
const BG = "#0b0e16";
const CHIP_BORDER = "#34405c";
const GRID = "#232b3f";
// The card is an image people share: it keeps its own fixed (dark) colours in
// both app themes, and an exported PNG cannot read CSS variables anyway, so
// these are the dark chart values written out, not tokens.
const CATEGORICAL = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];
const FAINT_LINE = "#4a5470";
const FONT = "system-ui, 'Segoe UI', Roboto, Arial, sans-serif";

const pct1 = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
const pp1 = (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}pp`;

function money(v: number, ccy: string, compact = false): string {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: ccy,
    maximumFractionDigits: 0,
    ...(compact ? { notation: "compact" as const, maximumFractionDigits: 1 } : {}),
  }).format(v);
}

/** "+€1,234" / "−€1,234": the prefix is the single source of sign, Intl's
 * own minus stripped — a negative amount behind a hardcoded "+" would
 * otherwise render "+-€123" (an all-down window's best day, say). */
function signedMoney(v: number, ccy: string): string {
  return (v >= 0 ? "+" : "−") + money(Math.abs(v), ccy).replace(/^[-−]/, "");
}

function fmtDate(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** Sectors as drawn: weight-desc, ≤7 slices. "Other" (the backend's
 * no-sector bucket) plus everything past the top 6 fold into one neutral
 * tail slice, so the named sectors keep the categorical hues. */
function donutSectors(data: SharePercent) {
  const withWeight = data.sectors.filter((s) => s.weight_pct > 0);
  const named = withWeight.filter((s) => s.name !== "Other");
  const tail = [...named.slice(6), ...withWeight.filter((s) => s.name === "Other")];
  const slices = named.slice(0, 6).map((s, i) => ({
    name: s.name,
    weight: s.weight_pct,
    move: s.move_pp,
    color: CATEGORICAL[i % CATEGORICAL.length],
  }));
  if (tail.length) {
    const move = tail.every((s) => s.move_pp == null)
      ? null
      : tail.reduce((a, s) => a + (s.move_pp ?? 0), 0);
    slices.push({
      name: "Other",
      weight: tail.reduce((a, s) => a + s.weight_pct, 0),
      move,
      color: FAINT_LINE,
    });
  }
  return slices;
}

function arcPath(cx: number, cy: number, r: number, a0: number, a1: number): string {
  const p = (a: number) => [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  const [x0, y0] = p(a0);
  const [x1, y1] = p(a1);
  return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${a1 - a0 > Math.PI ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

/** The two indexed lines, area under the portfolio, direct end labels. */
function Spark({ data, x, y, w, h }: { data: SharePercent; x: number; y: number; w: number; h: number }) {
  const you = data.series.map((p) => p.you);
  const bench = data.series.filter((p) => p.bench != null).map((p) => p.bench as number);
  const all = [...you, ...bench, 100];
  const lo = Math.min(...all) - 0.5;
  const hi = Math.max(...all) + 0.5;
  const labelW = 34;
  const px = (i: number, n: number) => x + (n <= 1 ? 0 : (i / (n - 1)) * (w - labelW));
  const py = (v: number) => y + h - 4 - ((v - lo) / (hi - lo)) * (h - 8);
  const path = (vals: number[]) =>
    vals.map((v, i) => `${i ? "L" : "M"} ${px(i, vals.length).toFixed(1)} ${py(v).toFixed(1)}`).join(" ");
  const endX = px(you.length - 1, you.length);
  const youEndY = py(you[you.length - 1]);
  const benchEndY = bench.length ? py(bench[bench.length - 1]) : null;
  const collide = benchEndY != null && Math.abs(youEndY - benchEndY) < 11;
  return (
    <g>
      <line x1={x} y1={py(100)} x2={endX} y2={py(100)} stroke={GRID} strokeDasharray="3 4" />
      <path d={`${path(you)} L ${endX} ${y + h - 2} L ${x} ${y + h - 2} Z`} fill="rgba(99,102,241,0.12)" />
      {bench.length > 0 && (
        <path d={path(bench)} fill="none" stroke="#c98500" strokeWidth={1.6} opacity={0.85} strokeLinejoin="round" />
      )}
      <path d={path(you)} fill="none" stroke="#818cf8" strokeWidth={2} strokeLinejoin="round" />
      <circle cx={endX} cy={youEndY} r={3} fill="#818cf8" stroke={BG} strokeWidth={1.5} />
      {benchEndY != null && (
        <circle cx={endX} cy={benchEndY} r={2.5} fill="#c98500" stroke={BG} strokeWidth={1.5} />
      )}
      <text x={endX + 6} y={youEndY + 3} fontSize={9.5} fontWeight={600} fill={INK} fontFamily={FONT}>
        You
      </text>
      {benchEndY != null && (
        <text
          x={endX + 6}
          y={benchEndY + 3 + (collide ? (benchEndY >= youEndY ? 10 : -10) : 0)}
          fontSize={9.5}
          fontWeight={600}
          fill={MUTED}
          fontFamily={FONT}
        >
          {data.benchmark}
        </text>
      )}
    </g>
  );
}

function SectionLabel({ x, y, children }: { x: number; y: number; children: string }) {
  return (
    <text x={x} y={y} fontSize={9.5} fontWeight={700} letterSpacing={0.9} fill={FAINT} fontFamily={FONT}>
      {children.toUpperCase()}
    </text>
  );
}

function Donut({
  data, x, y, center, sub,
}: { data: SharePercent; x: number; y: number; center: string; sub: string }) {
  const slices = donutSectors(data);
  const total = slices.reduce((a, s) => a + s.weight, 0) || 1;
  const cx = x + 44;
  const cy = y + 44;
  let a = -Math.PI / 2;
  const GAP = 0.028;
  return (
    <g>
      {slices.map((s) => {
        const sweep = (s.weight / total) * Math.PI * 2;
        const d = arcPath(cx, cy, 38, a + GAP, Math.max(a + GAP, a + sweep - GAP));
        a += sweep;
        return <path key={s.name} d={d} stroke={s.color} strokeWidth={12} fill="none" />;
      })}
      <text x={cx} y={cy - 1} textAnchor="middle" fontSize={12} fontWeight={700} fill={INK} fontFamily={FONT}>
        {center}
      </text>
      <text x={cx} y={cy + 11} textAnchor="middle" fontSize={9} fill={MUTED} fontFamily={FONT}>
        {sub}
      </text>
      {/* two-column weight list */}
      {slices.map((s, i) => {
        const col = i % 2;
        const row = Math.floor(i / 2);
        const lx = x + 104 + col * 112;
        const ly = y + 14 + row * 18;
        return (
          <g key={s.name}>
            <rect x={lx} y={ly - 7} width={8} height={8} rx={3} fill={s.color} />
            <text x={lx + 13} y={ly} fontSize={10} fill={LIST_INK} fontFamily={FONT}>
              {s.name.length > 11 ? s.name.slice(0, 10) + "…" : s.name}
            </text>
            <text x={lx + 104} y={ly} fontSize={10} textAnchor="end" fill={MUTED} fontFamily={FONT}>
              {s.weight.toFixed(0)}%
            </text>
          </g>
        );
      })}
    </g>
  );
}

/** Grouped calendar-slice bars — you vs the benchmark off one zero
 * baseline. Replaces the sector-contribution strip: contributions
 * collapse into one giant bar plus unreadable slivers whenever a single
 * sector dominates the book, while calendar slices stay comparable by
 * construction. Series identity keeps the sparkline's hues (You indigo,
 * benchmark amber); sign is carried by direction, not color. */
function BucketBars({ data, x, y, w, h }: { data: SharePercent; x: number; y: number; w: number; h: number }) {
  const rows = data.buckets ?? [];
  if (rows.length < 2) return null;
  const vals = rows.flatMap((b) => (b.bench_pct != null ? [b.you_pct, b.bench_pct] : [b.you_pct]));
  const pos = Math.max(0.1, ...vals.filter((v) => v > 0));
  const neg = Math.max(0, ...vals.filter((v) => v < 0).map((v) => -v));
  const labelH = 11; // bucket labels under the plot
  const padTop = 10; // headroom for the value labels
  const padBot = neg > 0 ? 10 : 2;
  const scale = (h - labelH - padTop - padBot) / (pos + neg);
  const zero = y + padTop + pos * scale;
  const groupW = w / rows.length;
  const barW = Math.max(3, Math.min(9, groupW / 2 - 2));
  const showValues = groupW >= 26;
  const labelEvery = groupW >= 20 ? 1 : 2;
  return (
    <g>
      <line x1={x} y1={zero} x2={x + w} y2={zero} stroke={GRID} />
      {rows.map((b, i) => {
        const cx = x + i * groupW + groupW / 2;
        const youX = b.bench_pct != null ? cx - 1 - barW : cx - barW / 2;
        const youH = Math.max(Math.abs(b.you_pct) * scale, 1);
        const youY = b.you_pct >= 0 ? zero - youH : zero;
        const benchH = b.bench_pct != null ? Math.max(Math.abs(b.bench_pct) * scale, 1) : 0;
        return (
          <g key={i}>
            <rect x={youX} y={youY} width={barW} height={youH} rx={1.5} fill="#818cf8" />
            {b.bench_pct != null && (
              <rect
                x={cx + 1}
                y={b.bench_pct >= 0 ? zero - benchH : zero}
                width={barW}
                height={benchH}
                rx={1.5}
                fill="#c98500"
                opacity={0.85}
              />
            )}
            {showValues && (
              <text
                x={cx}
                y={b.you_pct >= 0 ? youY - 3 : youY + youH + 8}
                textAnchor="middle"
                fontSize={7}
                fill={MUTED}
                fontFamily={FONT}
              >
                {(b.you_pct >= 0 ? "+" : "") + b.you_pct.toFixed(1)}
              </text>
            )}
            {i % labelEvery === 0 && (
              <text x={cx} y={y + h - 2} textAnchor="middle" fontSize={7.5} fill={FAINT} fontFamily={FONT}>
                {b.label}
              </text>
            )}
          </g>
        );
      })}
    </g>
  );
}

function EuroStat({ x, y, label, value, up }: { x: number; y: number; label: string; value: string; up?: boolean }) {
  return (
    <g>
      <text x={x} y={y} fontSize={8.5} fontWeight={700} letterSpacing={0.7} fill={FAINT} fontFamily={FONT}>
        {label.toUpperCase()}
      </text>
      <text x={x} y={y + 13} fontSize={11.5} fontWeight={600} fill={up ? GREEN : LIST_INK} fontFamily={FONT}>
        {value}
      </text>
    </g>
  );
}

function Logo({ x, y, s, id }: { x: number; y: number; s: number; id: string }) {
  const k = s / 48;
  return (
    <g transform={`translate(${x} ${y}) scale(${k})`}>
      <defs>
        <linearGradient id={id} x1="0" y1="48" x2="48" y2="0" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#6366f1" />
          <stop offset="100%" stopColor="#22d3ee" />
        </linearGradient>
      </defs>
      <rect width="48" height="48" rx="12" fill={`url(#${id})`} />
      <path d="M10 33 L19 24 L25 28 L37 15" stroke="white" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" fill="none" />
      <path d="M29 15 H37 V23" stroke="white" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" fill="none" />
    </g>
  );
}

/** The card. `full` is null for the percent tier — the amounts, when
 * present, are passed separately so the percent render can't touch them. */
export function ShareCardSvg({
  data, full, svgRef,
}: {
  data: SharePercent;
  full: ShareCardData | null;
  svgRef?: Ref<SVGSVGElement>;
}) {
  const hero = pct1(data.twr_pct);
  const heroColor = data.twr_pct >= 0 ? GREEN : RED;
  const chipW = data.period_label.length * 6 + 20;
  const sub =
    `time-weighted` + (data.bench_pct != null ? ` · ${data.benchmark} ${pct1(data.bench_pct)}` : "");
  const delta = data.bench_pct != null ? data.twr_pct - data.bench_pct : null;
  const sectorCount = data.sectors.filter((s) => s.weight_pct > 0).length;
  const ccy = full?.base_currency ?? "";
  // vertical flow differs per tier: full trades the movers strip for the
  // value line + euro stats, exactly like the approved mockups
  const hasMwr = data.mwr_pct != null;
  const sparkY = full ? (hasMwr ? 140 : 122) : hasMwr ? 128 : 112;
  const sparkH = full ? (hasMwr ? 56 : 62) : hasMwr ? 66 : 72;
  const allocY = full ? 206 : 208;
  const valueY = hasMwr ? 133 : 118;
  return (
    <svg
      ref={svgRef}
      width={W}
      height={H}
      viewBox={`0 0 ${W} ${H}`}
      xmlns="http://www.w3.org/2000/svg"
      // maxWidth shrinks the PREVIEW to the phone panel (360-412px viewports
      // used to clip the right edge — period chip and tier badge hidden);
      // export is untouched: cardToPng rasterizes the full viewBox at 3x.
      style={{ display: "block", maxWidth: "100%", height: "auto" }}
    >
      <defs>
        <radialGradient id="sc-glow" cx="0.88" cy="-0.08" r="1.1">
          <stop offset="0%" stopColor="rgba(99,102,241,0.13)" />
          <stop offset="60%" stopColor="rgba(99,102,241,0)" />
        </radialGradient>
      </defs>
      <rect width={W} height={H} fill={BG} />
      <rect width={W} height={H} fill="url(#sc-glow)" />
      {full && <rect width={W} height={3} fill={AMBER} />}

      <Logo x={18} y={16} s={22} id="sc-logo" />
      <text x={48} y={31} fontSize={14} fontWeight={700} fill={INK} fontFamily={FONT}>
        Portfolio
      </text>
      <rect x={W - 18 - chipW} y={18} width={chipW} height={18} rx={9} fill="none" stroke={CHIP_BORDER} />
      <text x={W - 18 - chipW / 2} y={30.5} textAnchor="middle" fontSize={10} fontWeight={600} letterSpacing={0.5} fill={MUTED} fontFamily={FONT}>
        {data.period_label}
      </text>

      <text x={18} y={84} fontSize={40} fontWeight={800} letterSpacing={-0.8} fill={heroColor} fontFamily={FONT}>
        {hero}
      </text>
      <text x={18} y={102} fontSize={11.5} fill={MUTED} fontFamily={FONT}>
        {sub}
      </text>
      {delta != null && (() => {
        // right-anchored so it can never collide with the sub text
        const label = `${pp1(delta)} ${delta >= 0 ? "ahead" : "behind"}`;
        const bw = label.length * 5.9 + 16;
        return (
          <g>
            <rect x={W - 18 - bw} y={92} width={bw} height={14} rx={7} fill={delta >= 0 ? "rgba(52,201,139,0.14)" : "rgba(239,106,98,0.14)"} />
            <text x={W - 18 - bw / 2} y={102.5} textAnchor="middle" fontSize={9.5} fontWeight={700} fill={delta >= 0 ? GREEN : RED} fontFamily={FONT}>
              {label}
            </text>
          </g>
        );
      })()}
      {data.mwr_pct != null && (
        <text x={18} y={117} fontSize={10.5} fill={MUTED} fontFamily={FONT}>
          your money · XIRR {pct1(data.mwr_pct)}
          {data.mwr_annualized ? "/yr" : ""}
          <tspan fill={FAINT}>  (deposit timing counted)</tspan>
        </text>
      )}
      {full && (
        <text x={18} y={valueY} fontSize={12.5} fontWeight={600} fill={INK} fontFamily={FONT}>
          {money(full.total_value, full.base_currency)}{" "}
          <tspan fill={full.period_pnl >= 0 ? GREEN : RED}>
            {signedMoney(full.period_pnl, full.base_currency)}
          </tspan>
          <tspan fill={MUTED} fontSize={10.5}> {data.period_label.toLowerCase()}</tspan>
        </text>
      )}

      <Spark data={data} x={18} y={sparkY} w={W - 36} h={sparkH} />

      <SectionLabel x={18} y={allocY}>Allocation by sector</SectionLabel>
      <Donut
        data={data}
        x={18}
        y={allocY + 8}
        center={full ? money(full.total_value, full.base_currency, true) : String(sectorCount)}
        sub={full ? `${sectorCount} sectors` : sectorCount === 1 ? "sector" : "sectors"}
      />

      {!full && (data.buckets ?? []).length >= 2 && (
        <g>
          <SectionLabel x={18} y={allocY + 116}>
            {`${{ week: "Weekly", month: "Monthly", year: "Yearly" }[data.bucket_unit] ?? ""} returns (%)`}
          </SectionLabel>
          {[
            { label: "You", color: "#818cf8" },
            { label: data.benchmark, color: "#c98500" },
          ].map((s, i, arr) => {
            // right-aligned swatch+name pairs on the section-label line
            const wOf = (t: string) => t.length * 4.8 + 15;
            const start = W - 18 - arr.slice(i).reduce((a, e) => a + wOf(e.label), 0);
            return (
              <g key={s.label}>
                <rect x={start} y={allocY + 109} width={7} height={7} rx={2} fill={s.color} />
                <text x={start + 10} y={allocY + 116} fontSize={8} fill={MUTED} fontFamily={FONT}>
                  {s.label}
                </text>
              </g>
            );
          })}
          <BucketBars data={data} x={18} y={allocY + 124} w={W - 36} h={76} />
        </g>
      )}
      {full && (
        <g>
          <SectionLabel x={18} y={allocY + 116}>{`The ${data.period_label} in ${ccy}`}</SectionLabel>
          <EuroStat x={18} y={allocY + 132} label="Dividends" value={"+" + money(full.dividends, ccy)} up={full.dividends > 0} />
          <EuroStat x={100} y={allocY + 132} label="Fees" value={"−" + money(full.fees, ccy).replace(/^[-−]/, "")} />
          {full.best_day && (
            <EuroStat
              x={182}
              y={allocY + 132}
              label="Best day"
              value={signedMoney(full.best_day.amount, ccy)}
              up={full.best_day.amount >= 0}
            />
          )}
          {full.worst_day && (
            <EuroStat
              x={268}
              y={allocY + 132}
              label="Worst day"
              value={signedMoney(full.worst_day.amount, ccy)}
              up={full.worst_day.amount > 0}
            />
          )}
          {full.holdings.length > 0 && (
            <g>
              <SectionLabel x={18} y={allocY + 168}>Top positions</SectionLabel>
              <text x={18} y={allocY + 184} fontSize={10.5} fill={LIST_INK} fontFamily={FONT}>
                {full.holdings
                  .slice(0, 3)
                  .map((h) => `${h.ticker} ${money(h.value, ccy, h.value >= 1000)}`)
                  .join("  ·  ")}
              </text>
            </g>
          )}
        </g>
      )}

      <line x1={18} y1={H - 30} x2={W - 18} y2={H - 30} stroke={GRID} />
      <text x={18} y={H - 13} fontSize={9.5} fill={FAINT} fontFamily={FONT}>
        {`Since ${fmtDate(data.since)} · ${fmtDate(data.as_of)}`}
      </text>
      {full ? (
        <g>
          <rect x={W - 18 - 112} y={H - 24} width={112} height={15} rx={7.5} fill="rgba(224,166,63,0.14)" />
          <text x={W - 18 - 56} y={H - 13} textAnchor="middle" fontSize={8.5} fontWeight={700} letterSpacing={0.6} fill={AMBER} fontFamily={FONT}>
            {`${ccy} AMOUNTS VISIBLE`}
          </text>
        </g>
      ) : (
        <text x={W - 18} y={H - 13} textAnchor="end" fontSize={8.5} fontWeight={700} letterSpacing={0.6} fill={GREEN} fontFamily={FONT}>
          ◈ % ONLY — NO AMOUNTS
        </text>
      )}
    </svg>
  );
}

/** Rasterize the card SVG at 3x (1080×1350) and hand back a PNG blob. */
export async function cardToPng(svg: SVGSVGElement): Promise<Blob> {
  const xml = new XMLSerializer().serializeToString(svg);
  const url = URL.createObjectURL(new Blob([xml], { type: "image/svg+xml;charset=utf-8" }));
  try {
    const img = new Image();
    await new Promise<void>((res, rej) => {
      img.onload = () => res();
      img.onerror = () => rej(new Error("Could not rasterize the card"));
      img.src = url;
    });
    const canvas = document.createElement("canvas");
    canvas.width = W * 3;
    canvas.height = H * 3;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas unavailable");
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    return await new Promise<Blob>((res, rej) =>
      canvas.toBlob((b) => (b ? res(b) : rej(new Error("PNG encoding failed"))), "image/png")
    );
  } finally {
    URL.revokeObjectURL(url);
  }
}

const PERIOD_OPTIONS: { value: SharePeriod; label: string }[] = [
  { value: "1m", label: "1 month" },
  { value: "ytd", label: "YTD" },
  { value: "1y", label: "1 year" },
  { value: "max", label: "All time" },
];

export function ShareModal({ onClose }: { onClose: () => void }) {
  const [period, setPeriod] = useState<SharePeriod>("ytd");
  const [tier, setTier] = useState<"percent" | "full">("percent");
  const [data, setData] = useState<ShareCardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const svgRef = useRef<SVGSVGElement | null>(null);

  useEffect(() => {
    let stale = false;
    setLoading(true);
    setError(null);
    api
      .shareCard(period)
      .then((d) => {
        if (!stale) setData(d);
      })
      .catch((e) => {
        if (!stale) {
          setError((e as Error).message);
          // Drop the previous period's payload: keeping it would render the
          // OLD card under the NEW period selector — and export it under the
          // new period's filename.
          setData(null);
        }
      })
      .finally(() => {
        if (!stale) setLoading(false);
      });
    return () => {
      stale = true;
    };
  }, [period]);

  async function exportCard(share: boolean) {
    if (!svgRef.current || !data) return;
    setBusy(true);
    setError(null);
    try {
      const blob = await cardToPng(svgRef.current);
      const name = `portfolio-${period}-${data.as_of}${tier === "full" ? "-full" : ""}.png`;
      const file = new File([blob], name, { type: "image/png" });
      if (share && navigator.canShare?.({ files: [file] })) {
        await navigator.share({ files: [file] });
      } else {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      }
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 60,
        background: "rgba(5, 8, 16, 0.65)",
        backdropFilter: "blur(3px)",
        display: "flex",
        alignItems: "flex-start",
        justifyContent: "center",
        overflowY: "auto",
        padding: "24px 12px",
      }}
    >
      <div className="panel" style={{ width: 400, maxWidth: "100%" }}>
        <div className="row-split">
          <h3 style={{ margin: 0 }}>Share performance</h3>
          <button type="button" onClick={onClose} aria-label="Close"><Icon name="close" inline /></button>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", margin: "10px 0" }}>
          <select value={period} onChange={(e) => setPeriod(e.target.value as SharePeriod)}>
            {PERIOD_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </select>
          <select
            value={tier}
            onChange={(e) => setTier(e.target.value as "percent" | "full")}
            title="What the card reveals"
          >
            <option value="percent">% only — safe to share</option>
            <option value="full">
              {currencySymbol(data?.base_currency).trim()} amounts visible
            </option>
          </select>
        </div>
        {tier === "full" && (
          <div style={{ color: "var(--amber)", fontSize: 12, marginBottom: 8 }}>
            This card shows your real amounts. Share deliberately.
          </div>
        )}
        {error && <ErrorNote message={error} />}
        {loading ? (
          <Spinner />
        ) : data ? (
          <div style={{ borderRadius: 14, overflow: "hidden", width: "fit-content", margin: "0 auto", maxWidth: "100%" }}>
            <ShareCardSvg data={data} full={tier === "full" ? data : null} svgRef={svgRef} />
          </div>
        ) : null}
        <div style={{ display: "flex", gap: 8, marginTop: 12, justifyContent: "flex-end" }}>
          <button type="button" disabled={busy || !data} onClick={() => void exportCard(false)}>
            Download PNG
          </button>
          <button type="button" disabled={busy || !data} onClick={() => void exportCard(true)}>
            {busy ? "Rendering…" : "Share…"}
          </button>
        </div>
      </div>
    </div>
  );
}
