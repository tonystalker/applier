import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold whitespace-nowrap shrink-0",
  {
    variants: {
      variant: {
        neutral: "bg-[var(--surface-stone)] border border-[var(--border-subtle)] text-[var(--ink-secondary)]",
        paper: "bg-white border border-[var(--border-subtle)] text-[var(--ink-secondary)]",
        success: "bg-[var(--success-bg)] border border-[var(--success-ink)]/15 text-[var(--success-ink)]",
        warning: "bg-[var(--warning-bg)] border border-[var(--warning-ink)]/15 text-[var(--warning-ink)]",
        danger: "bg-[var(--danger-bg)] border border-[var(--danger-ink)]/15 text-[var(--danger-ink)]",
        info: "bg-[var(--info-bg)] border border-[var(--info-ink)]/15 text-[var(--info-ink)]",
        peach: "bg-[var(--peach-highlight)]/65 text-[var(--ink-primary)]",
        obsidian: "bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] text-[var(--gold-accent)]",
        darkSuccess: "bg-emerald-500/15 border border-emerald-400/25 text-emerald-300",
        darkGold: "bg-[var(--gold-accent)]/15 border border-[var(--gold-accent)]/30 text-[var(--gold-accent)]",
        darkLavender: "bg-[var(--cobalt-tint)]/15 border border-[var(--cobalt-tint)]/30 text-[var(--cobalt-tint)]",
        darkPeach: "bg-white/5 border border-white/15 text-[var(--peach-highlight)]",
        imessage: "imessage-blue text-white",
      },
    },
    defaultVariants: {
      variant: "neutral",
    },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
