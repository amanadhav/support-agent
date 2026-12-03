import { CodeBlock } from "@/components/ui/code-block";
import type { Message } from "@/contract/protocol";

import type { Inspection } from "./inspection";
import { EmptyPanel } from "./panel";

function renderMessage(message: Message): string {
  return message.content
    .map((block) => {
      switch (block.type) {
        case "text":
          return block.text;
        case "tool_use":
          return `[tool_use ${block.name}] ${JSON.stringify(block.input)}`;
        case "tool_result":
          return `[tool_result${block.is_error ? " error" : ""}] ${block.content}`;
        default:
          return "[provider specific block]";
      }
    })
    .join("\n");
}

/** The exact prompt the model saw: system prompt, retrieved context, and the message history. */
export function PromptTab({ inspection }: { inspection: Inspection }) {
  const { prompt } = inspection;
  if (!prompt) {
    return (
      <EmptyPanel>
        {inspection.source === "live" ? "The prompt is recorded when the turn completes." : "No prompt was recorded."}
      </EmptyPanel>
    );
  }
  const messages = prompt.messages.map((message) => `${message.role.toUpperCase()}\n${renderMessage(message)}`);
  return (
    <div className="grid gap-3">
      <CodeBlock label="System prompt" value={prompt.system} copyable />
      {prompt.context ? <CodeBlock label="Context block" value={prompt.context} copyable /> : null}
      <CodeBlock label="Messages" value={messages.join("\n\n")} copyable />
      {prompt.tools.length > 0 ? <CodeBlock label="Tools offered" value={prompt.tools.join("\n")} /> : null}
    </div>
  );
}
