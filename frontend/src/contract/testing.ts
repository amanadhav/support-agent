/** Schema validation for tests. Not imported by app code, so ajv never reaches the bundle. */

import Ajv2020 from "ajv/dist/2020";
import addFormats from "ajv-formats";

import schema from "./events.schema.json";

const ajv = new Ajv2020({ strict: false, discriminator: false, allErrors: true });
addFormats(ajv);
ajv.addSchema(schema, "contract");

type ModelName = keyof typeof schema.$defs | "AgentEvent";

/** Returns the validation errors of `value` against a contract model. Empty means valid. */
export function contractErrors(model: ModelName, value: unknown): string[] {
  const ref = model === "AgentEvent" ? "contract#/properties/AgentEvent" : `contract#/$defs/${model}`;
  const validate = ajv.getSchema(ref);
  if (!validate) {
    return [`no schema for ${model}`];
  }
  if (validate(value)) {
    return [];
  }
  return (validate.errors ?? []).map(
    (error) => `${error.instancePath || "/"} ${error.message ?? "is invalid"}`,
  );
}
