import { cn } from "@/lib/cn";
import { prettyJson } from "@/lib/format";

import { CopyButton } from "./copy-button";

export interface CodeBlockProps {
  /** Heading shown above the block, also used for the copy button's accessible name. */
  label: string;
  /** Preformatted text, or any value to pretty-print as JSON. */
  value: unknown;
  copyable?: boolean;
  className?: string;
}

/**
 * A labelled block of preformatted text: tool payloads, prompts, traces. It scrolls on its
 * own and is focusable, so keyboard users can scroll long content.
 */
export function CodeBlock({ label, value, copyable = false, className }: CodeBlockProps) {
  const text = typeof value === "string" ? value : prettyJson(value);
  return (
    <div className={cn("min-w-0", className)}>
      <div className="flex h-7 items-center justify-between gap-2">
        <span className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">{label}</span>
        {copyable ? <CopyButton value={text} subject={label.toLowerCase()} /> : null}
      </div>
      <pre
        tabIndex={0}
        aria-label={label}
        className="max-h-64 overflow-auto rounded-md border border-line bg-sunken px-2.5 py-2 font-mono text-xs leading-5 whitespace-pre-wrap text-fg [overflow-wrap:anywhere]"
      >
        {text}
      </pre>
    </div>
  );
}
