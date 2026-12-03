"use client";

import { Tooltip } from "radix-ui";
import type { ReactNode } from "react";

export interface HintProps {
  label: ReactNode;
  children: ReactNode;
  side?: "top" | "right" | "bottom" | "left";
}

/**
 * A tooltip for controls whose meaning is not spelled out next to them. It supplements the
 * control's accessible name, it never replaces it. Needs a Tooltip.Provider above it.
 */
export function Hint({ label, children, side = "bottom" }: HintProps) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>{children}</Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content
          side={side}
          sideOffset={6}
          collisionPadding={8}
          className="z-50 max-w-64 animate-pop rounded-md bg-fg px-2 py-1 text-xs text-canvas shadow-pop"
        >
          {label}
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
