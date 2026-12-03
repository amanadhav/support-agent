"use client";

import { BadgeCheck, Cloud, Moon, PanelRightClose, PanelRightOpen, Plus, ShieldAlert, Sun } from "lucide-react";
import type { Ref } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Hint } from "@/components/ui/hint";
import type { CustomerContext, FallbackRecord } from "@/contract/protocol";
import { humanize } from "@/lib/format";
import { setTheme, useTheme } from "@/lib/theme";

const VERIFICATION_LABEL: Record<CustomerContext["verification"], string> = {
  none: "Unverified",
  email: "Email verified",
  pin: "PIN verified",
};

/** Who the agent believes it is talking to. Appears once identity is known, updates live. */
export function CustomerBadge({ customer }: { customer: CustomerContext }) {
  const verified = customer.verification !== "none";
  return (
    <div
      data-testid="customer-badge"
      aria-label={`Customer ${customer.name}, ${humanize(customer.tier)} plan, ${VERIFICATION_LABEL[customer.verification]}`}
      className="flex min-w-0 items-center gap-2 rounded-full border border-line bg-surface py-1 pr-2.5 pl-1"
    >
      <span
        aria-hidden
        className="grid size-6 shrink-0 place-items-center rounded-full bg-accent-soft text-2xs font-semibold text-accent-text"
      >
        {customer.name.charAt(0).toUpperCase()}
      </span>
      <span className="min-w-0 truncate text-xs font-medium">{customer.name}</span>
      <Badge tone="accent" className="hidden sm:inline-flex">
        {humanize(customer.tier)}
      </Badge>
      <Badge tone={verified ? "success" : "warning"} className="hidden md:inline-flex">
        {verified ? <BadgeCheck aria-hidden /> : null}
        {VERIFICATION_LABEL[customer.verification]}
      </Badge>
    </div>
  );
}

export interface HeaderProps {
  customer: CustomerContext | null;
  degraded: FallbackRecord | null;
  drawerOpen: boolean;
  onToggleDrawer: () => void;
  onNewConversation: () => void;
  drawerToggleRef: Ref<HTMLButtonElement>;
}

export function Header({
  customer,
  degraded,
  drawerOpen,
  onToggleDrawer,
  onNewConversation,
  drawerToggleRef,
}: HeaderProps) {
  const theme = useTheme();
  return (
    <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line bg-surface px-3 sm:px-4">
      <div className="flex items-center gap-2">
        <span aria-hidden className="grid size-7 place-items-center rounded-lg bg-accent text-accent-fg">
          <Cloud className="size-4" />
        </span>
        <h1 className="text-sm font-semibold tracking-tight">Nimbus Support</h1>
      </div>

      <div className="flex min-w-0 flex-1 items-center justify-center gap-2">
        {customer ? <CustomerBadge customer={customer} /> : null}
        {degraded ? (
          <Badge tone="warning" data-testid="degraded-indicator" title={degraded.user_notice ?? undefined}>
            <ShieldAlert aria-hidden />
            Degraded
          </Badge>
        ) : null}
      </div>

      <div className="flex items-center gap-1">
        <Hint label="New conversation">
          <Button variant="ghost" size="icon" aria-label="New conversation" onClick={onNewConversation}>
            <Plus aria-hidden />
          </Button>
        </Hint>
        <Hint label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}>
          <Button
            variant="ghost"
            size="icon"
            aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
          >
            {theme === "dark" ? <Sun aria-hidden /> : <Moon aria-hidden />}
          </Button>
        </Hint>
        <Hint label={drawerOpen ? "Close inspector" : "Open inspector"}>
          <Button
            ref={drawerToggleRef}
            variant="ghost"
            size="icon"
            aria-label={drawerOpen ? "Close inspector" : "Open inspector"}
            aria-expanded={drawerOpen}
            aria-controls="inspector"
            onClick={onToggleDrawer}
          >
            {drawerOpen ? <PanelRightClose aria-hidden /> : <PanelRightOpen aria-hidden />}
          </Button>
        </Hint>
      </div>
    </header>
  );
}
