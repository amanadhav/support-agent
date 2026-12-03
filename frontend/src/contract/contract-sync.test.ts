// @vitest-environment node
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import Ajv2020 from "ajv/dist/2020";
import addFormats from "ajv-formats";
import { describe, expect, it } from "vitest";

import { buildFixturesModule, buildTypes, parseJsonl, toLf } from "../../scripts/contract-lib.mjs";

import { FIXTURE_NAMES, FIXTURES } from "./fixtures.generated";
import { CONTRACT_VERSION, EVENT_TYPES, isAgentEvent, parseAgentEvent } from "./protocol";

const contractDir = path.dirname(fileURLToPath(import.meta.url));
const repoContracts = path.resolve(contractDir, "..", "..", "..", "contracts");
const hasRepoContracts = existsSync(path.join(repoContracts, "events.schema.json"));

function read(file: string): string {
  return toLf(readFileSync(file, "utf8"));
}

function fixtureFiles(dir: string): string[] {
  return readdirSync(dir)
    .filter((name) => name.endsWith(".jsonl"))
    .sort();
}

const schemaText = read(path.join(contractDir, "events.schema.json"));
const schema = JSON.parse(schemaText) as {
  version: string;
  properties: { AgentEvent: { discriminator: { mapping: Record<string, string> } } };
  $defs: Record<string, { properties?: Record<string, unknown> }>;
};

// Skipped for a standalone checkout of frontend/ (a Vercel build), where the repository
// root contracts/ directory is not present.
describe.skipIf(!hasRepoContracts)("copies match the repository root contract", () => {
  it("events.schema.json is identical", () => {
    expect(schemaText).toBe(read(path.join(repoContracts, "events.schema.json")));
  });

  it("the same set of fixtures exists on both sides", () => {
    expect(fixtureFiles(path.join(contractDir, "fixtures"))).toEqual(
      fixtureFiles(path.join(repoContracts, "fixtures")),
    );
  });

  it("every fixture is identical", () => {
    for (const file of fixtureFiles(path.join(repoContracts, "fixtures"))) {
      expect(read(path.join(contractDir, "fixtures", file)), file).toBe(
        read(path.join(repoContracts, "fixtures", file)),
      );
    }
  });
});

describe("generated files match their committed sources", () => {
  it("generated.ts is what gen:contract produces from the committed schema", async () => {
    expect(read(path.join(contractDir, "generated.ts"))).toBe(await buildTypes(schema));
  });

  it("fixtures.generated.ts is what gen:contract produces from the committed fixtures", () => {
    const sources: Record<string, string> = {};
    for (const file of fixtureFiles(path.join(contractDir, "fixtures"))) {
      sources[path.basename(file, ".jsonl")] = read(path.join(contractDir, "fixtures", file));
    }
    expect(read(path.join(contractDir, "fixtures.generated.ts"))).toBe(
      buildFixturesModule(sources),
    );
    expect([...FIXTURE_NAMES]).toEqual(Object.keys(sources).sort());
  });

  it("exposes the contract version of the schema", () => {
    expect(CONTRACT_VERSION).toBe(schema.version);
  });
});

describe("protocol", () => {
  it("lists exactly the event types of the schema discriminator", () => {
    const mapping = schema.properties.AgentEvent.discriminator.mapping;
    expect([...EVENT_TYPES].sort()).toEqual(Object.keys(mapping).sort());
  });

  it("classifies payloads without throwing", () => {
    expect(parseAgentEvent({ type: "heartbeat", seq: 1, ts: 1, turn_id: null })).toMatchObject({
      kind: "event",
    });
    expect(parseAgentEvent({ type: "tool.exploded", seq: 1 })).toEqual({
      kind: "unknown",
      type: "tool.exploded",
    });
    expect(parseAgentEvent({ seq: 1 }).kind).toBe("invalid");
    expect(parseAgentEvent({ type: "" }).kind).toBe("invalid");
    expect(parseAgentEvent({ type: 3 }).kind).toBe("invalid");
    expect(parseAgentEvent(null).kind).toBe("invalid");
    expect(parseAgentEvent("step").kind).toBe("invalid");
    expect(parseAgentEvent([{ type: "step" }]).kind).toBe("invalid");
  });

  it("does not treat inherited object keys as event types", () => {
    expect(isAgentEvent({ type: "toString" })).toBe(false);
    expect(isAgentEvent({ type: "constructor" })).toBe(false);
    expect(isAgentEvent({ type: "step" })).toBe(true);
  });
});

describe("fixtures", () => {
  const ajv = new Ajv2020({ strict: false, discriminator: false, allErrors: true });
  addFormats(ajv);
  ajv.addSchema(schema, "contract");
  const validateEvent = ajv.getSchema("contract#/properties/AgentEvent");

  it.each(FIXTURE_NAMES)("%s validates against the schema, event by event", (name) => {
    expect(validateEvent).toBeDefined();
    FIXTURES[name].forEach((event, index) => {
      const valid = validateEvent?.(event);
      expect(valid, `${name}[${index}] ${JSON.stringify(validateEvent?.errors)}`).toBe(true);
    });
  });

  // The generated types mark every field of a server model as present. That holds because
  // the backend serialises defaults. The fixtures are the proof kept under test.
  it.each(FIXTURE_NAMES)("%s serialises every declared field, defaults included", (name) => {
    const mapping = schema.properties.AgentEvent.discriminator.mapping;
    for (const event of FIXTURES[name]) {
      const definition = mapping[event.type]?.replace("#/$defs/", "") ?? "";
      const declared = Object.keys(schema.$defs[definition]?.properties ?? {});
      expect(declared.length, event.type).toBeGreaterThan(0);
      expect(Object.keys(event).sort(), `${name} seq ${event.seq}`).toEqual(declared.sort());
    }
  });

  it.each(FIXTURE_NAMES)("%s follows the documented event ordering", (name) => {
    const events = FIXTURES[name];
    const types = events.map((event) => event.type);
    expect(types[0]).toBe("session");
    expect(types[1]).toBe("turn.started");
    expect(types.at(-1)).toBe("turn.completed");
    expect(types.at(-2)).toBe("trace");
    expect(types.filter((type) => type === "message.completed")).toHaveLength(1);
    expect(types.filter((type) => type === "turn.completed")).toHaveLength(1);
    events.forEach((event, index) => {
      expect(event.seq).toBe(index + 1);
      expect(event.turn_id === null).toBe(event.type === "session");
      if (index > 0) {
        expect(event.ts).toBeGreaterThanOrEqual(events[index - 1]?.ts ?? 0);
      }
    });
  });

  it("parseJsonl ignores blank lines and CRLF line endings", () => {
    expect(parseJsonl('{"a":1}\r\n\r\n{"a":2}\n')).toEqual([{ a: 1 }, { a: 2 }]);
  });
});
