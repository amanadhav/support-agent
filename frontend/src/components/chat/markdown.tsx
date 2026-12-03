"use client";

import { memo, useMemo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import type { Citation, RetrievedChunk } from "@/contract/protocol";

import { CitationChip } from "./citation-chip";

const CITATION_HREF = "#cite-";

/** Turns "[2]" into a link the renderer swaps for a chip. Real links "[x](y)" are left alone. */
export function linkCitations(text: string): string {
  return text.replace(/\[(\d{1,2})\](?!\()/g, (_, n: string) => `[${n}](${CITATION_HREF}${n})`);
}

export interface MarkdownProps {
  text: string;
  citations: readonly Citation[];
  hits?: readonly RetrievedChunk[];
}

function MarkdownImpl({ text, citations, hits = [] }: MarkdownProps) {
  const components = useMemo<Components>(
    () => ({
      a({ href, children, node: _node, ...props }) {
        if (href?.startsWith(CITATION_HREF)) {
          const n = Number(href.slice(CITATION_HREF.length));
          const citation = citations.find((item) => item.n === n);
          if (!citation) {
            return <span>[{n}]</span>;
          }
          return (
            <CitationChip citation={citation} chunk={hits.find((hit) => hit.chunk_id === citation.chunk_id)} />
          );
        }
        return (
          <a href={href} target="_blank" rel="noreferrer noopener" {...props}>
            {children}
          </a>
        );
      },
    }),
    [citations, hits],
  );
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
      {linkCitations(text)}
    </ReactMarkdown>
  );
}

/** Assistant markdown with citation chips. Memoised so earlier turns do not re-render per token. */
export const Markdown = memo(MarkdownImpl);
