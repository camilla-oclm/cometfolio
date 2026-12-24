// The unit tests run in Node. Only what they use of node:fs is declared here
// (the contrast test reads styles.css), so @types/node is not needed.
declare module "node:fs" {
  export function readdirSync(path: URL, options: { recursive: true; encoding: "utf8" }): string[];
  export function readFileSync(path: URL | string, encoding: "utf8"): string;
}
