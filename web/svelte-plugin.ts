import type { BunPlugin } from "bun";
import { compile } from "svelte/compiler";

const styles = new Map<string, string>();

export const svelte: BunPlugin = {
  name: "svelte",
  setup(build) {
    build.onLoad({ filter: /\.svelte$/ }, async ({ path }) => {
      const result = compile(await Bun.file(path).text(), { filename: path, generate: "client", css: "external" });
      for (const warning of result.warnings) console.warn(`${path}: ${warning.message}`);
      let code = result.js.code;
      if (result.css?.code) {
        styles.set(path + ".css", result.css.code);
        code = `import ${JSON.stringify(path + ".css")};\n` + code;
      }
      return { contents: code, loader: "js" };
    });
    build.onResolve({ filter: /\.svelte\.css$/ }, ({ path }) => ({ path, namespace: "svelte-css" }));
    build.onLoad({ filter: /.*/, namespace: "svelte-css" }, ({ path }) => ({ contents: styles.get(path) ?? "", loader: "css" }));
  },
};
