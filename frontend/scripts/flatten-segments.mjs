// Runs after `next build`. The router asks for its prefetch files by a dotted
// name (goals/__next.!KGFwcCk.goals.__PAGE__.txt). On Windows the exporter
// (Next 16.5) leaves the backslashes of the path in that name, so the files
// land in nested folders (goals/__next.!KGFwcCk/goals/__PAGE__.txt) and every
// prefetch is a 404. This gives them the name that is asked for. Where the
// exporter got it right there is no such folder, and nothing happens.
import { readdir, rename, rm } from "node:fs/promises";
import path from "node:path";

const out = path.resolve(import.meta.dirname, "..", "out");
const entries = await readdir(out, { recursive: true, withFileTypes: true });
const nested = new Set();
let renamed = 0;

for (const entry of entries) {
  if (!entry.isFile()) continue;
  const parts = path.relative(out, path.join(entry.parentPath, entry.name)).split(path.sep);
  const at = parts.findIndex((part) => part.startsWith("__next."));
  if (at < 0 || at === parts.length - 1) continue;
  const folder = path.join(out, ...parts.slice(0, at));
  await rename(path.join(out, ...parts), path.join(folder, parts.slice(at).join(".")));
  nested.add(path.join(folder, parts[at]));
  renamed += 1;
}
for (const folder of nested) await rm(folder, { recursive: true });
if (renamed > 0) console.log(`Renamed ${renamed} prefetch files.`);
