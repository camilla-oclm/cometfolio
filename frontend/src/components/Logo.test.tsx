import { readFileSync } from "node:fs";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import Logo from "./Logo";

describe("Logo", () => {
  it("every copy on the page has its own gradients, and its shapes point at them", () => {
    const html = renderToStaticMarkup(<><Logo size={22} /><Logo size={28} /></>);
    const ids = [...html.matchAll(/<(?:linear|radial)Gradient id="([^"]+)"/g)].map((m) => m[1]);
    const used = [...html.matchAll(/(?:fill|stroke)="url\(#([^)]+)\)"/g)].map((m) => m[1]);
    expect(ids).toHaveLength(4);
    expect(new Set(ids).size).toBe(4);
    expect([...used].sort()).toEqual([...ids].sort());
  });

  it("draws the same shapes as the icon file", () => {
    const file = readFileSync(new URL("../../public/favicon.svg", import.meta.url), "utf8");
    const html = renderToStaticMarkup(<Logo />);
    const shapes = (svg: string) => ({
      paths: [...svg.matchAll(/<path d="([^"]+)"/g)].map((m) => m[1]),
      tile: svg.match(/<rect[^>]* fill="([^"]+)" stroke="([^"]+)"/)?.slice(1),
      ends: [...svg.matchAll(/<linearGradient[^>]*? (x1="[^"]+" y1="[^"]+" x2="[^"]+" y2="[^"]+")/g)].map((m) => m[1]),
      stops: [...svg.matchAll(/offset="([^"]+)" stop-color="([^"]+)"/g)].map((m) => m.slice(1)),
    });
    expect(shapes(html)).toEqual(shapes(file));
    expect(shapes(file).paths).toHaveLength(2);
    expect(shapes(file).stops).toHaveLength(5);
  });
});
