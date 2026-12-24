import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";

import config from "../vite.config";

// run.sh and the README's Quick start send the browser to one address. Vite 8
// left to itself listened on ::1 only (what "localhost" resolves to first on
// the laptop), so that address was refused: the dev server must name it.
const server = config.server ?? {};
const devUrl = `http://${server.host}:${server.port}`;

describe("the dev server", () => {
  it("listens on the address run.sh and the README give", () => {
    expect(server.host).toBe("127.0.0.1");
    expect(server.port).toBe(5173);
    const runSh = readFileSync(new URL("../../run.sh", import.meta.url), "utf8");
    const readme = readFileSync(new URL("../../README.md", import.meta.url), "utf8");
    expect(runSh).toContain(`Frontend → ${devUrl}`);
    expect(readme).toContain(`Then open **${devUrl}**`);
  });

  it("still forwards /api to the backend", () => {
    expect(server.proxy).toEqual({ "/api": "http://127.0.0.1:8000" });
  });
});
