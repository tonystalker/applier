"use client";

import * as React from "react";
import { motion } from "motion/react";
import { Check } from "lucide-react";
import { cn } from "@/lib/utils";
import { AnimatedNumber } from "./animated-number";

export interface ProgressChecklistItem {
  id: string;
  label: string;
  done: boolean;
}

export interface ProgressChecklistProps {
  items: ProgressChecklistItem[];
  completionPct: number;
  statusLabel: string;
  className?: string;
}

export function ProgressChecklist({
  items,
  completionPct,
  statusLabel,
  className,
}: ProgressChecklistProps) {
  const safePct = Number.isFinite(completionPct)
    ? Math.max(0, Math.min(100, Math.round(completionPct)))
    : 0;

  return (
    <div className={cn("space-y-3", className)}>
      <div className="flex items-center justify-between gap-2 text-xs font-semibold text-[var(--ink-secondary)]">
        <span>{statusLabel}</span>
        <span className="font-mono text-[var(--ink-primary)]">
          <AnimatedNumber value={safePct} suffix="%" />
        </span>
      </div>

      <div
        className="h-2 w-full rounded-full bg-[var(--surface-stone)] border border-[var(--border-subtle)] overflow-hidden"
        aria-hidden="true"
      >
        <motion.div
          className={cn(
            "h-full rounded-full",
            safePct >= 100
              ? "bg-[var(--success-ink)]"
              : "bg-gradient-to-r from-[var(--cobalt-500)] to-[var(--cobalt-600)]"
          )}
          initial={false}
          animate={{ width: `${safePct}%` }}
          transition={{ type: "spring", stiffness: 260, damping: 28 }}
        />
      </div>

      {items.length > 0 && (
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-0.5">
          {items.map((item) => (
            <li
              key={item.id}
              className={cn(
                "flex items-center gap-2 rounded-xl border px-2.5 py-1.5 text-xs transition-colors",
                item.done
                  ? "bg-[var(--success-bg)]/55 border-[var(--success-ink)]/15 text-[var(--success-ink)]"
                  : "bg-white border-[var(--border-subtle)] text-[var(--ink-secondary)]"
              )}
            >
              <span
                className={cn(
                  "h-4 w-4 rounded-full inline-flex items-center justify-center shrink-0 border",
                  item.done
                    ? "bg-[var(--success-ink)] border-[var(--success-ink)] text-white"
                    : "bg-[var(--surface-stone)] border-[var(--border-strong)]"
                )}
              >
                {item.done && <Check className="w-2.5 h-2.5" />}
              </span>
              <span className={cn("truncate", item.done && "font-medium")}>{item.label}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
