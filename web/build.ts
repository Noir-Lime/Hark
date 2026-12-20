// Builds the settings page into a folder: `bun run build` builds it into dist, which ships with Hark.
import { rmSync } from "node:fs";
import { join } from "node:path";
import { svelte } from "./svelte-plugin";

const here = import.meta.dir;

/** Builds the page into `outdir`, which is emptied first so that nothing stale stays in it.
 *  Returns the files written, by name, with their sizes in bytes. */
export async function build(outdir: string, minify = true): Promise<Record<string, number>> {
  rmSync(outdir, { recursive: true, force: true });
  const result = await Bun.build({
    entrypoints: [join(here, "index.html")],
    outdir,
    target: "browser",
    minify,
    plugins: [svelte],
    // Svelte's production code. Both lines are needed: unless NODE_ENV is "production", Bun also
    // applies the "development" condition, which wins — and the page would ship with Svelte's
    // development checks and console warnings (and would differ with the NODE_ENV of whoever builds).
    conditions: ["browser", "production"],
    define: { "process.env.NODE_ENV": '"production"' },
  });
  for (const log of result.logs) console.log(log);
  if (!result.success) throw new Error("the settings page could not be built");
  return Object.fromEntries(result.outputs.map((out) => [out.path.slice(out.path.lastIndexOf("/") + 1), out.size]));
}

if (import.meta.main) {
  for (const [name, size] of Object.entries(await build(join(here, "dist")))) console.log(name, size);
}
