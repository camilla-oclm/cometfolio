/** The benchmarks the app offers by name; the API accepts any Yahoo symbol. */
export const BENCHMARKS: Record<string, string> = {
  SPY: "S&P 500",
  URTH: "MSCI World",
  QQQ: "Nasdaq-100",
  ACWI: "MSCI ACWI",
};

export const benchmarkName = (symbol: string): string => BENCHMARKS[symbol] ?? symbol;
