import { LifeBuoy } from "lucide-react";

import { Badge, type BadgeTone } from "@/components/ui/badge";
import type { Ticket } from "@/contract/protocol";
import { humanize } from "@/lib/format";

const PRIORITY_TONE: Record<Ticket["priority"], BadgeTone> = {
  low: "neutral",
  normal: "neutral",
  high: "warning",
  urgent: "danger",
};

/** The support ticket opened when the conversation is handed to a person. */
export function TicketCard({ ticket }: { ticket: Ticket }) {
  return (
    <section
      aria-label={`Support ticket ${ticket.ticket_id}`}
      className="animate-enter rounded-xl border border-line bg-surface p-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <LifeBuoy aria-hidden className="size-4 text-accent-text" />
        <h3 className="text-sm font-semibold">Handed to the support team</h3>
        <Badge tone={PRIORITY_TONE[ticket.priority]}>{humanize(ticket.priority)} priority</Badge>
      </div>
      <p className="mt-1.5 text-sm leading-5 text-fg-muted">{ticket.summary}</p>
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 border-t border-line pt-3 text-xs">
        <dt className="text-fg-subtle">Ticket</dt>
        <dd className="font-mono text-fg">{ticket.ticket_id}</dd>
        <dt className="text-fg-subtle">Queue</dt>
        <dd className="text-fg">{ticket.queue}</dd>
        <dt className="text-fg-subtle">Reason</dt>
        <dd className="text-fg">{humanize(ticket.reason)}</dd>
      </dl>
    </section>
  );
}
