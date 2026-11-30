// Copies the reusable trading-terminal assets (stylesheet, INR formatter) that the trading-terminal adapter
// extracted into .build/, so the unified UI is built on the existing terminal's look and money formatting.
// The copies are build inputs and are not committed.
import { copyFileSync, existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, "..", "..", ".build", "trading-terminal", "assets");
const dst = join(here, "..", "src", "vendor", "trading-terminal");
const files = ["terminal.css", "format-inr-paise.js"];
if (!files.every((f) => existsSync(join(src, f)))) {
  console.error("trading-terminal assets not found in .build/. Run `make setup` (it builds the trading-terminal adapter) first.");
  process.exit(1);
}
mkdirSync(dst, { recursive: true });
for (const f of files) copyFileSync(join(src, f), join(dst, f));
