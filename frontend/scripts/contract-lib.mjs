// Pure helpers behind `npm run gen:contract`.
//
// They are shared with src/contract/contract-sync.test.ts so the test can prove that the
// committed generated files are exactly what this code produces from the committed schema
// and fixtures.

import { compile } from "json-schema-to-typescript";

/**
 * Models the client sends. Their defaulted fields stay optional in TypeScript because the
 * server fills them in. Every other model is server output: pydantic serialises each field,
 * defaults included, so the generated type marks all of them as present.
 */
export const CLIENT_INPUT_MODELS = new Set([
  "ChatStreamRequest",
  "InterruptRequest",
  "VoiceHello",
  "VoiceUserTranscript",
  "VoiceInterrupt",
  "VoicePing",
]);

const TYPES_BANNER = `/* eslint-disable */
// GENERATED FILE. Do not edit.
// Source: contracts/events.schema.json (copied to src/contract/events.schema.json).
// Regenerate with: npm run gen:contract`;

const FIXTURES_BANNER = `// GENERATED FILE. Do not edit.
// Source: contracts/fixtures/*.jsonl (copied to src/contract/fixtures/).
// Regenerate with: npm run gen:contract`;

/** Keys whose values map a property or definition name to a schema, not keyword to value. */
const NAME_MAP_KEYS = new Set(["properties", "$defs", "definitions", "patternProperties"]);

/** Normalise line endings so generated output is identical on every platform. */
export function toLf(text) {
  return text.replace(/\r\n?/g, "\n");
}

function isPlainObject(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Remove annotations that only add noise to generated types.
 *
 * Pydantic stamps a `title` on every property, which json-schema-to-typescript would turn
 * into a named alias (`export type StepId = string`). A `default` next to a `$ref` makes the
 * generator emit a duplicate of the referenced type (`Channel1`). Neither affects the shape.
 */
function stripAnnotations(node, keepTitle) {
  if (Array.isArray(node)) {
    return node.map((item) => stripAnnotations(item, false));
  }
  if (!isPlainObject(node)) {
    return node;
  }
  const out = {};
  for (const [key, value] of Object.entries(node)) {
    if (key === "default" || (key === "title" && !keepTitle)) {
      continue;
    }
    if (NAME_MAP_KEYS.has(key) && isPlainObject(value)) {
      out[key] = Object.fromEntries(
        Object.entries(value).map(([name, schema]) => [name, stripAnnotations(schema, false)]),
      );
    } else {
      out[key] = stripAnnotations(value, false);
    }
  }
  return out;
}

function prepareDefinition(name, definition) {
  const prepared = stripAnnotations(definition, true);
  if (isPlainObject(prepared.properties) && !CLIENT_INPUT_MODELS.has(name)) {
    prepared.required = Object.keys(prepared.properties);
  }
  return prepared;
}

/**
 * Reshape the exported contract schema for type generation:
 * the root unions (AgentEvent, VoiceClientMessage) become named definitions, and server
 * output models get every property marked required.
 */
export function prepareSchema(schema) {
  const defs = {};
  for (const [name, definition] of Object.entries(schema.$defs ?? {})) {
    defs[name] = prepareDefinition(name, definition);
  }
  const rootProperties = {};
  for (const [name, root] of Object.entries(schema.properties ?? {})) {
    if (!isPlainObject(root) || typeof root.$ref !== "string") {
      defs[name] = { ...stripAnnotations(root, false), title: name };
    }
    rootProperties[name] = { $ref: `#/$defs/${name}` };
  }
  return {
    $schema: schema.$schema,
    title: "ContractModels",
    description: `Index of the root models of contract version ${schema.version}.`,
    type: "object",
    additionalProperties: false,
    properties: rootProperties,
    required: Object.keys(rootProperties),
    $defs: Object.fromEntries(Object.entries(defs).sort(([a], [b]) => a.localeCompare(b))),
  };
}

/** json-schema-to-typescript adds a provenance note to every definition. Drop it. */
function stripProvenanceNotes(source) {
  return source
    .replace(/^ \* This interface was referenced by .*\n \* via the `definition` .*\n/gm, "")
    .replace(/^ \*\n \*\/\n/gm, " */\n")
    .replace(/^\/\*\*\n \*\/\n/gm, "");
}

/** Generate the TypeScript source for src/contract/generated.ts. */
export async function buildTypes(schema) {
  const body = await compile(prepareSchema(schema), "ContractModels", {
    bannerComment: TYPES_BANNER,
    additionalProperties: false,
    unreachableDefinitions: true,
    strictIndexSignatures: false,
    style: { printWidth: 100, singleQuote: false, semi: true, trailingComma: "all" },
  });
  const version = JSON.stringify(schema.version);
  return `${stripProvenanceNotes(toLf(body))}\nexport const CONTRACT_VERSION = ${version};\n`;
}

/** Parse one .jsonl fixture into its events. Blank lines are ignored. */
export function parseJsonl(text) {
  return toLf(text)
    .split("\n")
    .filter((line) => line.trim() !== "")
    .map((line) => JSON.parse(line));
}

/**
 * Generate the TypeScript source for src/contract/fixtures.generated.ts.
 * `fixtures` maps the scenario name (file name without extension) to the .jsonl text.
 */
export function buildFixturesModule(fixtures) {
  const names = Object.keys(fixtures).sort();
  const lines = [FIXTURES_BANNER, "", 'import type { AgentEvent } from "./generated";', ""];
  lines.push(`export const FIXTURE_NAMES = ${JSON.stringify(names)} as const;`, "");
  lines.push("export type FixtureName = (typeof FIXTURE_NAMES)[number];", "");
  lines.push("export const FIXTURES: Record<FixtureName, AgentEvent[]> = {");
  for (const name of names) {
    lines.push(`  ${JSON.stringify(name)}: [`);
    for (const event of parseJsonl(fixtures[name])) {
      lines.push(`    ${JSON.stringify(event)},`);
    }
    lines.push("  ],");
  }
  lines.push("};", "");
  return lines.join("\n");
}
