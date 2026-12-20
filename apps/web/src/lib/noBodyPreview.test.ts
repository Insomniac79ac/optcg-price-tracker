import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// Fails if a backend body preview field reappears anywhere in the web source.
const SRC = path.resolve(__dirname, "..");
const SELF = path.resolve(__dirname, "noBodyPreview.test.ts");
const PATTERN = new RegExp("body_" + "preview|body" + "Preview");

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out);
    else if (/\.(ts|tsx|js|jsx|mjs|cjs)$/.test(entry.name) && full !== SELF) out.push(full);
  }
  return out;
}

describe("backend body preview guard", () => {
  it("finds no body preview field under apps/web/src", () => {
    const files = walk(SRC);
    expect(files.length).toBeGreaterThan(100);
    const hits = files.filter((f) => PATTERN.test(fs.readFileSync(f, "utf8"))).map((f) => path.relative(SRC, f));
    expect(hits).toEqual([]);
  });
});
