import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.join(__dirname, "src");
const distDir = path.join(__dirname, "dist");
fs.mkdirSync(distDir, { recursive: true });

const jsResult = await build({
  entryPoints: [path.join(srcDir, "app.ts")],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2022"],
  write: false,
});

const bundledJs = jsResult.outputFiles[0].text.replace(/<\/script>/gi, "<\\/script>");
const cssText = fs.readFileSync(path.join(srcDir, "styles.css"), "utf8");
const template = fs.readFileSync(path.join(srcDir, "template.html"), "utf8");

// Use callback functions in replace() so '$' patterns in minified JS/CSS are never interpreted
const finalHtml = template
  .replace("/*__INLINE_CSS__*/", () => cssText)
  .replace("/*__INLINE_JS__*/", () => bundledJs);

// Verify extracted inline script parses cleanly as valid JS
const scriptMatch = finalHtml.match(/<script>([\s\S]*?)<\/script>/);
if (!scriptMatch) {
  throw new Error("Inline <script> block not found in built HTML.");
}
new vm.Script(scriptMatch[1]);

const outFile = path.join(distDir, "app.html");
fs.writeFileSync(outFile, finalHtml, "utf8");
const kb = (Buffer.byteLength(finalHtml, "utf8") / 1024).toFixed(1);
console.log(`Built & verified self-contained MCP App -> ${outFile} (${kb} KB)`);
