import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { Field } from "./ui";

describe("Field (the shared form field)", () => {
  it("links the label to its control, so a tap focuses it and a reader names it", () => {
    const html = renderToStaticMarkup(
      <Field label="Ticker">
        <input placeholder="AAPL" />
      </Field>,
    );
    const forId = /<label[^>]*for="([^"]+)"/.exec(html)?.[1];
    const inputId = /<input[^>]*id="([^"]+)"/.exec(html)?.[1];
    expect(forId).toBeTruthy();
    expect(forId).toBe(inputId);
  });

  it("links a select and a textarea too, and keeps an id the caller gave", () => {
    const sel = renderToStaticMarkup(
      <Field label="Type"><select><option>A</option></select></Field>,
    );
    expect(/<label[^>]*for="([^"]+)"/.exec(sel)?.[1]).toBe(/<select[^>]*id="([^"]+)"/.exec(sel)?.[1]);
    const own = renderToStaticMarkup(
      <Field label="Notes"><textarea id="mine" /></Field>,
    );
    expect(own).toContain('for="mine"');
  });

  it("gives two fields two different ids", () => {
    const html = renderToStaticMarkup(
      <>
        <Field label="A"><input /></Field>
        <Field label="B"><input /></Field>
      </>,
    );
    const ids = [...html.matchAll(/<input[^>]*id="([^"]+)"/g)].map((m) => m[1]);
    expect(new Set(ids).size).toBe(2);
  });

  it("makes a checkbox one tappable row: the label wraps the box and its words", () => {
    const html = renderToStaticMarkup(
      <Field label="Enabled">
        <input type="checkbox" defaultChecked />
      </Field>,
    );
    expect(html).toMatch(/<label[^>]*class="[^"]*switch-row[^"]*"[^>]*>\s*<input[^>]*type="checkbox"[^>]*\/?>\s*<span>Enabled<\/span><\/label>/);
  });

  it("names a group of several controls by its label", () => {
    const html = renderToStaticMarkup(
      <Field label="Schedule">
        <div><input /><input /></div>
      </Field>,
    );
    const labelled = /aria-labelledby="([^"]+)"/.exec(html)?.[1];
    expect(labelled).toBeTruthy();
    expect(html).toContain(`id="${labelled}"`);
  });
});
