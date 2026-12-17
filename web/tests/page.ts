// What the page tests need: the built page opened in a stand-in browser (happy-dom), a wire between
// it and the server that a test can cut, hold or answer on, and a user's hands and eyes.

import { GlobalRegistrator } from "@happy-dom/global-registrator";
import { readFileSync } from "node:fs";
import type { State } from "../src/lib/api";
import type { Fetch, Server } from "./fake";

export const DIST = new URL("../dist/", import.meta.url).pathname;

/** The connection between the page and the server. */
export type Wire = {
  cut: boolean; // true: nothing gets through, as when Hark has quit
  instead: Response | null; // answers the next request in the server's place
  asked: string[]; // what the page asked for: "GET api/state"
  under: number; // requests that are under way
  held: boolean;
  hold: () => void; // from now on requests wait…
  release: () => void; // …until this
};

let wire: Wire;
let opened = 0;
let written: string[] = []; // what the page wrote to the console (it should write nothing)
const WAYS = ["log", "info", "warn", "error", "debug"] as const;
const real = Object.fromEntries(WAYS.map((way) => [way, console[way]]));
const pause = (): Promise<void> => new Promise((done) => setTimeout(done, 0));

/** Opens the built page at the server's address (plus "#history" or the like) and waits until it has loaded. */
export async function open(server: Server, hash = ""): Promise<Wire> {
  let gate: Promise<void> | null = null;
  let lift = (): void => {};
  const line: Wire = {
    cut: false,
    instead: null,
    asked: [],
    under: 0,
    held: false,
    hold: () => {
      line.held = true;
      gate = new Promise((done) => (lift = done));
    },
    release: () => {
      line.held = false;
      gate = null;
      lift();
    },
  };
  const through: Fetch = async (input, init) => {
    line.asked.push(`${init?.method ?? "GET"} ${String(input).slice(server.base.length)}`);
    line.under += 1;
    try {
      if (gate) await gate;
      if (line.cut) throw new TypeError("Load failed");
      if (line.instead) {
        const answer = line.instead;
        line.instead = null;
        return answer;
      }
      return await server.fetch(input, init);
    } finally {
      line.under -= 1;
    }
  };
  wire = line;

  GlobalRegistrator.register({ url: server.base + hash });
  globalThis.fetch = through as typeof fetch;
  written = [];
  for (const way of WAYS) console[way] = (...said: unknown[]) => void written.push(`${way}: ${said.join(" ")}`);
  // The page as it was built: the body of dist/index.html, and the script that it names. (A fresh
  // address for every page, or the script would run only once.)
  const html = readFileSync(DIST + "index.html", "utf8");
  document.body.innerHTML = html.slice(html.indexOf("<body>") + 6, html.indexOf("</body>"));
  const script = /<script type="module"[^>]* src="\.\/([^"]+)"/.exec(html)![1];
  await import(`${DIST}${script}?page=${(opened += 1)}`);
  await settle();
  return line;
}

/** Closes the page. Returns what it wrote to the console while it was open. */
export async function close(): Promise<string[]> {
  for (const way of WAYS) console[way] = real[way];
  if (GlobalRegistrator.isRegistered) await GlobalRegistrator.unregister();
  return written;
}

/** Waits until the page has its answers and has shown them (or, while requests are held, a moment). */
export async function settle(): Promise<void> {
  for (let quiet = 0; quiet < 2; ) {
    await pause();
    quiet = wire.under > 0 && !wire.held ? 0 : quiet + 1;
  }
}

/** What the server holds now, asked the way the page asks. */
export async function stateOf(server: Server): Promise<State> {
  return (await (await server.fetch(server.base + "api/state")).json()) as State;
}

/** A change made behind the page's back, as Hark's menu makes them. */
export async function elsewhere(server: Server, to: string, body: object): Promise<void> {
  const { token } = await stateOf(server);
  const answer = await server.fetch(server.base + "api/" + to, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Hark-Token": token },
    body: JSON.stringify(body),
  });
  if (!answer.ok) throw new Error(`the change was refused: ${answer.status}`);
}

// ---------------------------------------------------------------- what a user sees

const clean = (text: string | null): string => (text ?? "").replace(/\s+/g, " ").trim();

/** The names of the tabs; the chosen one is marked with a star. */
export function tabs(): string[] {
  return [...document.querySelectorAll('[role="tab"]')].map((tab) => clean(tab.textContent) + (tab.getAttribute("aria-selected") === "true" ? "*" : ""));
}

/** The section that is shown — or the whole page when there are no sections (nothing was loaded yet). */
export function panel(): Element {
  const shown = [...document.querySelectorAll('[role="tabpanel"]')].filter((one) => !one.hasAttribute("hidden"));
  if (shown.length > 1) throw new Error("more than one section is shown");
  return shown[0] ?? document.body;
}

/** All the text in view. */
export function seen(): string {
  return clean(document.querySelector("header")!.textContent) + "\n" + clean(panel().textContent);
}

/** The status line. */
export function status(): string {
  return clean(document.querySelector('[role="status"]')!.textContent);
}

/** The text of every element of one kind in the section that is shown: "li", ".term", "legend". */
export function all(selector: string): string[] {
  return [...panel().querySelectorAll(selector)].map((one) => clean(one.textContent));
}

/** The field or box whose label reads (or begins with) this: the first one in the section that is
 *  shown — or in a part of it, like one entry of the history. */
export function field(label: string, inside: Element = panel()): HTMLInputElement & HTMLTextAreaElement {
  const labels = [...inside.querySelectorAll("label")];
  const found = labels.find((one) => clean(one.textContent) === label) ?? labels.find((one) => clean(one.textContent).startsWith(label));
  if (!found) throw new Error(`no field is labelled “${label}”`);
  const control = found.querySelector("input, textarea") ?? document.getElementById(found.getAttribute("for") ?? "");
  if (!control) throw new Error(`the label “${label}” has no field`);
  return control as HTMLInputElement & HTMLTextAreaElement;
}

export function has(label: string): boolean {
  return [...panel().querySelectorAll("label")].some((one) => clean(one.textContent).startsWith(label));
}

/** The button that reads this, or is named so for a screen reader ("Remove Siobhan"): in the section
 *  that is shown, in the notice above it, or among the suggestions under the status line. */
export function button(name: string): HTMLButtonElement | undefined {
  return [...panel().querySelectorAll("button"), ...document.querySelectorAll<HTMLButtonElement>(".notice button, .offers button")].find(
    (one) => (one.getAttribute("aria-label") ?? clean(one.textContent)) === name,
  );
}

/** The entry of the history that was written at this time. */
export function entryAt(time: string): Element {
  const found = [...panel().querySelectorAll(".entries li")].find((one) => clean(one.querySelector(".when")?.textContent ?? "").startsWith(time));
  if (!found) throw new Error(`the history shows no entry of ${time}`);
  return found;
}

/** What the buttons of something read, in their order; one that is switched off is in brackets. */
export function buttons(inside: Element): string[] {
  return [...inside.querySelectorAll("button")].map((one) => (one.disabled ? `(${clean(one.textContent)})` : clean(one.textContent)));
}

// ---------------------------------------------------------------- what a user does

export async function choose(tab: string): Promise<void> {
  const found = [...document.querySelectorAll<HTMLElement>('[role="tab"]')].find((one) => clean(one.textContent) === tab);
  if (!found) throw new Error(`there is no tab “${tab}”`);
  found.click();
  await settle();
}

/** Types into a field (in place of what is there). */
export async function type(label: string, text: string, inside?: Element): Promise<void> {
  const into = field(label, inside);
  into.focus();
  into.value = text;
  into.dispatchEvent(new Event("input", { bubbles: true }));
  await settle();
}

export async function press(name: string): Promise<void> {
  const found = button(name);
  if (!found) throw new Error(`there is no button “${name}”`);
  if (found.disabled) throw new Error(`the button “${name}” is switched off`);
  found.focus(); // (most browsers move the focus to a button that is clicked)
  found.click();
  await settle();
}

/** Clicks a radio button or a check box. */
export async function tick(label: string): Promise<void> {
  const control = field(label);
  if (control.disabled || control.closest("fieldset")?.disabled) throw new Error(`“${label}” is switched off`);
  control.focus();
  control.click();
  await settle();
}

/** The user comes back to the window. */
export async function focus(): Promise<void> {
  window.dispatchEvent(new Event("focus"));
  await settle();
}
