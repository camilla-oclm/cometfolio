// @vitest-environment jsdom
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PhoneFold from "./PhoneFold";

let phone = false;
let listeners: (() => void)[] = [];
let root: Root;
let box: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  listeners = [];
  vi.stubGlobal("matchMedia", () => ({
    get matches() {
      return phone;
    },
    addEventListener: (_: string, f: () => void) => listeners.push(f),
    removeEventListener: () => {},
  }));
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
  vi.unstubAllGlobals();
});

const show = (open = false) =>
  act(() =>
    root.render(
      <PhoneFold title="Income" note="On" aside={<i>aside</i>} open={open}>
        <input />
      </PhoneFold>
    )
  );
const rotate = (to: boolean) =>
  act(() => {
    phone = to;
    listeners.forEach((f) => f());
  });
const button = () => box.querySelector("button")!;
const body = () => box.querySelector<HTMLElement>("[id]")!;

describe("PhoneFold", () => {
  it("is a plain open panel on a desktop: no button, no note", () => {
    phone = false;
    show();
    expect(box.querySelector("button")).toBeNull();
    expect(body().hidden).toBe(false);
    expect(box.querySelector(".row-split")!.textContent).toBe("Incomeaside");
  });

  it("is closed on a phone, draws its body on the first tap and keeps it after", () => {
    phone = true;
    show();
    expect(button().textContent).toBe("IncomeOn");
    expect(button().getAttribute("aria-expanded")).toBe("false");
    expect(box.querySelector("input")).toBeNull();
    act(() => button().click());
    const input = box.querySelector("input")!;
    input.value = "half typed";
    act(() => button().click());
    expect(body().hidden).toBe(true);
    expect(box.querySelector("input")).toBe(input);
  });

  it("keeps the body through a rotation", () => {
    phone = true;
    show(true);
    const input = box.querySelector("input")!;
    rotate(false);
    expect(box.querySelector("input")).toBe(input);
    expect(box.querySelector("button")).toBeNull();
  });

  it("opens when `open` turns true later, unless the reader has closed it", () => {
    phone = true;
    show(false);
    show(true);
    expect(body().hidden).toBe(false);
    act(() => button().click());
    show(true);
    expect(body().hidden).toBe(true);
  });

  it("folds on a desktop too with `keep`, and remembers what the reader left", () => {
    phone = false;
    localStorage.clear();
    const kept = (open = false) =>
      act(() =>
        root.render(
          <PhoneFold title="Income" note="On" keep="test.income" open={open}>
            <input />
          </PhoneFold>
        )
      );
    kept();
    expect(button().getAttribute("aria-expanded")).toBe("false");
    act(() => button().click());
    expect(body().hidden).toBe(false);
    // A later visit: another mount, same browser.
    act(() => root.unmount());
    root = createRoot(box);
    kept();
    expect(body().hidden).toBe(false);
    act(() => button().click());
    act(() => root.unmount());
    root = createRoot(box);
    kept(true); // what the reader chose wins over `open`
    expect(body().hidden).toBe(true);
    localStorage.clear();
  });
});

describe("PhoneFold with a link that leads to it", () => {
  let moved: number;
  let resized: () => void;
  const real = Element.prototype.scrollIntoView;
  beforeEach(() => {
    phone = false;
    moved = 0;
    Element.prototype.scrollIntoView = () => void moved++;
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(f: () => void) {
          resized = f;
        }
        observe() {}
        disconnect() {
          resized = () => {};
        }
      }
    );
  });
  afterEach(() => {
    Element.prototype.scrollIntoView = real;
    localStorage.clear();
  });
  const arrive = (jump: boolean) =>
    act(() =>
      root.render(
        <PhoneFold title="Income" keep="test.jump" jump={jump}>
          <input />
        </PhoneFold>
      )
    );

  it("opens, comes to the top and stays there while the page fills in, until the reader moves", () => {
    arrive(true);
    expect(body().hidden).toBe(false);
    expect(moved).toBe(1);
    resized();
    expect(moved).toBe(2);
    window.dispatchEvent(new Event("wheel"));
    resized();
    expect(moved).toBe(2);
    expect(localStorage.getItem("portfolio.folds")).toBeNull(); // the reader did not unfold it
    act(() => button().click());
    expect(body().hidden).toBe(true);
  });

  it("does nothing without such a link", () => {
    arrive(false);
    expect(body().hidden).toBe(true);
    expect(moved).toBe(0);
  });
});
