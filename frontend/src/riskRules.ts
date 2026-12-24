import { fmtPct, fmtPct1 } from "./format";

/** About a year of trading days: from here the annualized figure no longer
 * needs the "rough" caveat. */
const YEAR_DAYS = 250;

/** The Risk page's "annualized" sub-line under the return (review C7): none
 * when it is missing or rounds to the same figure as the return (it would
 * repeat it, e.g. a one-year window). Under a year it is a rough
 * extrapolation and says so; at a year or more it is a plain yearly rate. */
export function annualizedLine(
  sampleDays: number,
  periodReturn: number | null | undefined,
  annualized: number | null | undefined,
): string | undefined {
  if (annualized == null) return undefined;
  if (periodReturn != null && fmtPct1(periodReturn) === fmtPct1(annualized)) return undefined;
  if (sampleDays >= YEAR_DAYS) return `${fmtPct(annualized)} a year, annualized`;
  return `≈ ${fmtPct(annualized)} annualized — rough under a year`;
}
