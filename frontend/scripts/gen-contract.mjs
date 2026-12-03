// Copies the contract artifacts from the repository root into src/contract/ and generates
// the TypeScript that the app builds against. The outputs are committed so the frontend
// builds standalone (Vercel uses frontend/ as the project root).
//
// Usage: npm run gen:contract

import { mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { buildFixturesModule, buildTypes, toLf } from "./contract-lib.mjs";

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const sourceDir = path.resolve(frontendRoot, "..", "contracts");
const targetDir = path.join(frontendRoot, "src", "contract");

async function readSource(relativePath) {
  try {
    return toLf(await readFile(path.join(sourceDir, relativePath), "utf8"));
  } catch (error) {
    throw new Error(
      `Cannot read ${path.join(sourceDir, relativePath)}. gen:contract needs the repository ` +
        "root contracts/ directory. A standalone checkout of frontend/ uses the committed copies.",
      { cause: error },
    );
  }
}

async function main() {
  const schemaText = await readSource("events.schema.json");
  const fixtureFiles = (await readdir(path.join(sourceDir, "fixtures")))
    .filter((name) => name.endsWith(".jsonl"))
    .sort();
  if (fixtureFiles.length === 0) {
    throw new Error(`No .jsonl fixtures found in ${path.join(sourceDir, "fixtures")}`);
  }

  const fixtures = {};
  for (const file of fixtureFiles) {
    fixtures[path.basename(file, ".jsonl")] = await readSource(path.join("fixtures", file));
  }

  // Remove stale fixture copies so a renamed or deleted scenario does not linger.
  await rm(path.join(targetDir, "fixtures"), { recursive: true, force: true });
  await mkdir(path.join(targetDir, "fixtures"), { recursive: true });

  await writeFile(path.join(targetDir, "events.schema.json"), schemaText);
  for (const file of fixtureFiles) {
    await writeFile(
      path.join(targetDir, "fixtures", file),
      fixtures[path.basename(file, ".jsonl")],
    );
  }
  await writeFile(path.join(targetDir, "generated.ts"), await buildTypes(JSON.parse(schemaText)));
  await writeFile(path.join(targetDir, "fixtures.generated.ts"), buildFixturesModule(fixtures));

  console.warn(
    `contract: copied schema and ${fixtureFiles.length} fixtures, generated types in ` +
      path.relative(frontendRoot, targetDir),
  );
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exitCode = 1;
});
