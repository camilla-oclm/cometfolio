/** A positive or negative amount typed as text -> number; undefined when it
 * doesn't read as one. The rule of the backend's importer._parse_money: a
 * comma is a decimal comma unless it splits groups of exactly three digits
 * ("1,500" is 1500, "250,50" is 250.5, "0,125" is 0.125); with both, the
 * rightmost is the decimal mark ("1.500,50", "1,500.50"). */
export function parseDecimal(raw: string): number | undefined {
  let s = raw.replace(/\s/g, "");
  const comma = s.lastIndexOf(",");
  const dot = s.lastIndexOf(".");
  if (comma >= 0 && dot >= 0) {
    const [group, mark] = comma > dot ? [".", ","] : [",", "."];
    if (!new RegExp(`^[-+]?\\d{1,3}(\\${group}\\d{3})+\\${mark}\\d*$`).test(s)) return undefined;
    s = s.split(group).join("").replace(mark, ".");
  } else if (comma >= 0) {
    const one = s.match(/^([-+]?)(\d*),(\d+)$/);
    if (one && (/^0*$/.test(one[2]) || one[3].length !== 3)) s = `${one[1]}${one[2] || "0"}.${one[3]}`;
    else if (/^[-+]?\d{1,3}(,\d{3})+$/.test(s)) s = s.split(",").join("");
    else return undefined;
  }
  return /^[-+]?(\d+(\.\d*)?|\.\d+)$/.test(s) ? Number(s) : undefined;
}
