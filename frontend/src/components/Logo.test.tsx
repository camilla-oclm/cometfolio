import { readFileSync } from "node:fs";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import Logo from "./Logo";

describe("Logo", () => {
  it("every copy on the page has its own gradients, and its shapes point at them", () => {
    const html = renderToStaticMarkup(<><Logo size={22} /><Logo size={28} /></>);
    const ids = [...html.matchAll(/<(?:linear|radial)Gradient id="([^"]+)"/g)].map((m) => m[1]);
    const used = [...html.matchAll(/(?:fill|stroke)="url\(#([^)]+)\)"/g)].map((m) => m[1]);
    expect(ids).toHaveLength(6);
    expect(new Set(ids).size).toBe(6);
    expect([...used].sort()).toEqual([...ids].sort());
  });

  it("draws the same shapes as the icon file", () => {
    const file = readFileSync(new URL("../../public/favicon.svg", import.meta.url), "utf8");
    const html = renderToStaticMarkup(<Logo />);
    const shapes = (svg: string) => [
      svg.match(/<path[^>]* d="([^"]+)"/)?.[1] ?? svg.match(/<path d="([^"]+)"/)?.[1],
      svg.match(/<circle cx="(\d+)" cy="(\d+)" r="([\d.]+)"/)?.slice(1),
      [...svg.matchAll(/stop-color="([^"]+)"/g)].map((m) => m[1]),
    ];
    expect(shapes(html)).toEqual(shapes(file));
    expect(shapes(file)[0]).toBeTruthy();
  });
});
