"use client";

import { BookOpen, Cloud, DoorOpen, UserRound, Wallet } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { humanize } from "@/lib/format";

import { useChat } from "./store-context";

const PROMPTS = [
  {
    icon: BookOpen,
    title: "Ask a policy question",
    text: "Can I get a refund if I was charged three weeks ago on the Pro plan?",
  },
  {
    icon: Wallet,
    title: "Fix an account issue",
    text: "I was charged twice this month. My email is bob@startup.example",
  },
  {
    icon: Cloud,
    title: "Try something out of scope",
    text: "What is the weather in Phoenix today?",
  },
  {
    icon: DoorOpen,
    title: "Talk to a person",
    text: "I want to speak to a human agent about my contract.",
  },
] as const;

/** The first screen: what the agent can do, prompts that exercise each capability, demo accounts. */
export function EmptyState() {
  const send = useChat((state) => state.send);
  const config = useChat((state) => state.config);
  const accounts = config?.demo_accounts ?? [];
  return (
    <div className="grid gap-8 py-4 sm:py-10">
      <header className="grid gap-2">
        <h2 className="text-2xl font-semibold tracking-tight text-balance">How can we help today?</h2>
        <p className="max-w-xl text-md text-fg-muted">
          Ask about plans, billing, and policies, or let the assistant look into your account. It shows its
          work as it goes, and asks before it changes anything.
        </p>
      </header>

      <section aria-labelledby="prompts-heading" className="grid gap-3">
        <h3 id="prompts-heading" className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">
          Try a conversation
        </h3>
        <ul className="grid gap-2 sm:grid-cols-2">
          {PROMPTS.map(({ icon: Icon, title, text }) => (
            <li key={title}>
              <button
                type="button"
                onClick={() => void send(text)}
                className="flex h-full w-full items-start gap-3 rounded-xl border border-line bg-surface p-3.5 text-left transition-colors hover:border-line-strong hover:bg-raised"
              >
                <Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-accent-text" />
                <span className="min-w-0">
                  <span className="block text-sm font-medium">{title}</span>
                  <span className="mt-0.5 block text-xs leading-5 text-fg-muted">{text}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      {accounts.length > 0 ? (
        <section aria-labelledby="accounts-heading" className="grid gap-3">
          <h3 id="accounts-heading" className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">
            Demo accounts
          </h3>
          <ul className="grid gap-2 sm:grid-cols-2">
            {accounts.map((account) => (
              <li key={account.email}>
                <button
                  type="button"
                  onClick={() => void send(`Hi, my email is ${account.email}. Can you look at my account?`)}
                  className="flex w-full items-center gap-3 rounded-xl border border-line bg-surface px-3.5 py-2.5 text-left transition-colors hover:border-line-strong hover:bg-raised"
                >
                  <UserRound aria-hidden className="size-4 shrink-0 text-fg-subtle" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-mono text-xs">{account.email}</span>
                    <span className="block text-2xs text-fg-subtle">
                      {account.scenario} &middot; {account.pin_hint}
                    </span>
                  </span>
                  <Badge tone="neutral">{humanize(account.tier)}</Badge>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
