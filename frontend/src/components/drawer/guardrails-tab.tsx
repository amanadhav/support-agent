import { Badge, type BadgeTone } from "@/components/ui/badge";
import { humanize } from "@/lib/format";

import type { Inspection } from "./inspection";
import { EmptyPanel, KeyValues } from "./panel";

const VERDICT_TONE: Record<string, BadgeTone> = { grounded: "success", ungrounded: "danger", error: "danger" };

function Heading({ children }: { children: string }) {
  return <h4 className="mb-2 text-2xs font-medium tracking-wide text-fg-subtle uppercase">{children}</h4>;
}

/** Verification verdict, guardrail records, and every fallback hop. */
export function GuardrailsTab({ inspection }: { inspection: Inspection }) {
  const { verification, guardrails, fallbacks } = inspection;
  if (!verification && guardrails.length === 0 && fallbacks.length === 0) {
    return <EmptyPanel>No checks fired and no fallbacks were needed.</EmptyPanel>;
  }
  return (
    <div className="grid gap-5">
      {verification ? (
        <section>
          <Heading>Verification</Heading>
          <div className="grid gap-2 rounded-lg border border-line bg-surface p-3">
            <div className="flex items-center gap-2">
              <Badge tone={VERDICT_TONE[verification.verdict] ?? "neutral"}>{humanize(verification.verdict)}</Badge>
              <span className="text-xs text-fg-muted">Outcome: {humanize(verification.outcome)}</span>
            </div>
            {verification.unsupported_claims.length > 0 ? (
              <ul className="list-disc pl-4 text-xs text-fg-muted">
                {verification.unsupported_claims.map((claim) => (
                  <li key={claim}>{claim}</li>
                ))}
              </ul>
            ) : null}
          </div>
        </section>
      ) : null}
      {guardrails.length > 0 ? (
        <section>
          <Heading>Guardrails</Heading>
          <ul className="grid gap-2">
            {guardrails.map((record, index) => (
              <li key={`${record.kind}-${index}`} className="rounded-lg border border-line bg-surface p-3">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-medium">{humanize(record.kind)}</span>
                  <Badge tone="warning">{humanize(record.outcome)}</Badge>
                </div>
                <p className="mt-1 text-xs text-fg-muted">{record.detail}</p>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {fallbacks.length > 0 ? (
        <section>
          <Heading>Fallback hops</Heading>
          <ol className="grid gap-2">
            {fallbacks.map((hop, index) => {
              const rows: [string, string][] = [
                ["Reason", humanize(hop.reason)],
                ["From", hop.from_target],
                ["To", hop.to_target],
              ];
              if (hop.user_notice) {
                rows.push(["Notice", hop.user_notice]);
              }
              return (
                <li key={`${hop.from_target}-${index}`} className="rounded-lg border border-line bg-surface p-3">
                  <KeyValues rows={rows} />
                </li>
              );
            })}
          </ol>
        </section>
      ) : null}
    </div>
  );
}
