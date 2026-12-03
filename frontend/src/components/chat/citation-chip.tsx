"use client";

import { Popover } from "radix-ui";

import type { Citation, RetrievedChunk } from "@/contract/protocol";

export interface CitationChipProps {
  citation: Citation;
  /** The retrieved chunk the citation points at, when the turn's retrieval is known. */
  chunk?: RetrievedChunk | undefined;
}

/** A [n] marker in a reply. Opens the source title, section, and the retrieved snippet. */
export function CitationChip({ citation, chunk }: CitationChipProps) {
  return (
    <Popover.Root>
      <Popover.Trigger
        aria-label={`Source ${citation.n}: ${citation.title}`}
        className="mx-0.5 inline-flex h-[1.125rem] min-w-[1.125rem] -translate-y-px items-center justify-center rounded bg-accent-soft px-1 align-baseline text-2xs font-semibold text-accent-text tabular transition-colors hover:bg-accent hover:text-accent-fg"
      >
        {citation.n}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          side="top"
          sideOffset={6}
          collisionPadding={12}
          className="z-50 w-80 max-w-[calc(100vw-1.5rem)] animate-pop rounded-lg border border-line-strong bg-raised p-3 text-left shadow-pop"
        >
          <p className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">Source {citation.n}</p>
          <p className="mt-1 text-sm font-semibold text-fg">{citation.title}</p>
          {citation.section ? <p className="text-xs text-fg-muted">{citation.section}</p> : null}
          {chunk ? (
            <p className="mt-2 max-h-40 overflow-auto border-l-2 border-line-strong pl-2.5 text-xs leading-5 text-fg-muted">
              {chunk.text}
            </p>
          ) : null}
          <Popover.Arrow className="fill-raised stroke-line-strong" />
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
