// What ships: dist is the page built from the sources as they are now, it holds nothing else, and
// it keeps to the rules of the server's content policy (no inline script or style, nothing from
// elsewhere, no code made from text).

import { expect, test } from "bun:test";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { build } from "../build";

const WEB = new URL("../", import.meta.url).pathname;
const DIST = join(WEB, "dist");
const read = (folder: string, name: string): string => readFileSync(join(folder, name), "utf8");
const html = read(DIST, "index.html");
const files = readdirSync(DIST).sort();
const named = [...html.matchAll(/\s(?:src|href)="([^"]*)"/g)].map((found) => found[1]);

test("index.html has no inline script and no inline style", () => {
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)];
  expect(scripts.length).toBe(1);
  for (const [, attributes, inside] of scripts) {
    expect(attributes).toContain(" src=");
    expect(inside.trim()).toBe("");
  }
  expect(html).not.toMatch(/<style\b/i);
  expect(html).not.toMatch(/\sstyle\s*=/i);
  expect(html).not.toMatch(/\son[a-z]+\s*=/i); // no onclick="…"
  expect(html).not.toMatch(/<base\b/i);
  expect(html).toContain('<div id="app"></div>');
});

test("index.html names only files of dist, beside itself; dist holds nothing else", () => {
  expect(named.length).toBe(2); // a script and a style sheet
  for (const name of named) expect(name).toMatch(/^\.\/chunk-[a-z0-9]+\.(js|css)$/);
  expect(["index.html", ...named.map((name) => name.slice(2))].sort()).toEqual(files);
});

test("the scripts make no code from text, and the page loads nothing from elsewhere", () => {
  const scripts = files.filter((name) => name.endsWith(".js"));
  const sheets = files.filter((name) => name.endsWith(".css"));
  expect(scripts.length).toBe(1);
  expect(sheets.length).toBe(1);
  for (const name of scripts) {
    const code = read(DIST, name);
    expect(code).not.toContain("eval(");
    expect(code).not.toContain("new Function");
    expect(code).not.toMatch(/\bimport\s*\(/); // no further files asked for
    expect(code).not.toMatch(/localStorage|sessionStorage|document\.cookie|XMLHttpRequest|WebSocket|sendBeacon/);
  }
  for (const name of sheets) {
    const sheet = read(DIST, name);
    expect(sheet).not.toMatch(/@import|url\(/);
    expect(sheet).toContain("white-space:pre-wrap"); // a snippet's line breaks are shown
  }
});

test("the sources keep to the rules: text only through {…}, no style attributes, nothing stored, no console", () => {
  const sources = [join(WEB, "index.html"), ...readdirSync(join(WEB, "src"), { recursive: true }).map((name) => join(WEB, "src", String(name)))].filter((name) =>
    /\.(svelte|ts|html|css)$/.test(name),
  );
  expect(sources.length).toBeGreaterThan(6);
  for (const name of sources) {
    const source = readFileSync(name, "utf8");
    for (const banned of ["{@html", " style=", "eval(", "new Function", "localStorage", "sessionStorage", "document.cookie", "console.", "innerHTML", "http://", "https://"]) {
      expect(`${name}: ${source.includes(banned) ? banned : "fine"}`).toBe(`${name}: fine`);
    }
  }
});

test("dist is the build of the sources as they are now", async () => {
  const fresh = mkdtempSync(join(tmpdir(), "hark-web-"));
  try {
    await build(fresh);
    expect(readdirSync(fresh).sort()).toEqual(files);
    for (const name of files) expect(`${name}: ${read(fresh, name) === read(DIST, name) ? "the same" : "differs — run bun run build"}`).toBe(`${name}: the same`);
  } finally {
    rmSync(fresh, { recursive: true, force: true });
  }
});

test("the page is built with Svelte's production code, not its development checks", async () => {
  // Svelte asks the esm-env package which it is. In a build that is not minified, Bun names the
  // files it took: false.js is "not development"; true.js is there once, for "in a browser".
  const fresh = mkdtempSync(join(tmpdir(), "hark-web-"));
  try {
    const names = Object.keys(await build(fresh, false));
    const code = read(fresh, names.find((name) => name.endsWith(".js"))!);
    expect([...code.matchAll(/^\/\/ node_modules\/esm-env\/(\S+)$/gm)].map((found) => found[1])).toEqual(["true.js", "false.js"]);
    expect(code.split("if (true_default)").length - 1).toBe(0);
    expect(code.split("if (false_default)").length - 1).toBeGreaterThan(10);
  } finally {
    rmSync(fresh, { recursive: true, force: true });
  }
});
