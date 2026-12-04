"use client";

import * as React from "react";
import { LayoutGroup, motion } from "motion/react";
import { cn } from "@/lib/utils";

export interface ContinuousTabItem<T extends string = string> {
  id: T;
  label: string;
  icon?: React.ReactNode;
}

export interface ContinuousTabsProps<T extends string = string> {
  items: ContinuousTabItem<T>[];
  value: T;
  onValueChange: (value: T) => void;
  ariaLabel: string;
  disabled?: boolean;
  variant?: "pill" | "segmented" | "underline";
  tone?: "light" | "obsidian";
  className?: string;
  buttonClassName?: string;
}

export function ContinuousTabs<T extends string = string>({
  items,
  value,
  onValueChange,
  ariaLabel,
  disabled = false,
  variant = "segmented",
  tone = "light",
  className,
  buttonClassName,
}: ContinuousTabsProps<T>) {
  const instanceId = React.useId();

  if (variant === "underline") {
    const isObsidian = tone === "obsidian";
    return (
      <LayoutGroup id={`underline-${instanceId}`}>
        <nav
          aria-label={ariaLabel}
          className={cn("flex gap-1 overflow-x-auto no-scrollbar snap-x snap-mandatory", className)}
        >
          {items.map((item) => {
            const isActive = value === item.id;
            return (
              <button
                key={item.id}
                type="button"
                disabled={disabled}
                aria-current={isActive ? "page" : undefined}
                onClick={() => onValueChange(item.id)}
                className={cn(
                  "relative shrink-0 snap-start min-h-[42px] px-3 sm:px-4 py-2.5 text-xs sm:text-sm font-semibold whitespace-nowrap transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cobalt-600)]/40 rounded-t-lg disabled:opacity-50 disabled:cursor-not-allowed",
                  isObsidian
                    ? isActive
                      ? "text-white"
                      : "text-slate-400 hover:text-white"
                    : isActive
                      ? "text-[var(--ink-primary)]"
                      : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]",
                  buttonClassName
                )}
              >
                <span className="relative z-10 inline-flex items-center gap-2">
                  {item.icon}
                  {item.label}
                </span>
                {isActive && (
                  <motion.span
                    layoutId={`active-underline-${instanceId}`}
                    transition={{ type: "spring", stiffness: 560, damping: 36 }}
                    className={cn(
                      "absolute inset-x-1 bottom-0 h-0.5 rounded-full",
                      isObsidian ? "bg-[var(--cobalt-500)]" : "bg-[var(--cobalt-600)]"
                    )}
                  />
                )}
              </button>
            );
          })}
        </nav>
      </LayoutGroup>
    );
  }

  const isPill = variant === "pill";
  const isObsidian = tone === "obsidian";

  return (
    <LayoutGroup id={`tabs-${instanceId}`}>
      <div
        role="group"
        aria-label={ariaLabel}
        className={cn(
          "inline-flex items-center p-1 border shadow-2xs",
          isObsidian
            ? isPill
              ? "rounded-full bg-[var(--obsidian-900)] border-[var(--obsidian-border)]"
              : "rounded-xl bg-[var(--obsidian-950)] border-[var(--obsidian-border)]"
            : isPill
              ? "rounded-full bg-[var(--surface-stone)] border-[var(--border-strong)]"
              : "rounded-xl bg-[var(--surface-stone)] border-[var(--border-subtle)]",
          className
        )}
      >
        {items.map((item) => {
          const isActive = value === item.id;
          return (
            <button
              key={item.id}
              type="button"
              disabled={disabled}
              aria-pressed={isActive}
              onClick={() => onValueChange(item.id)}
              className={cn(
                "relative inline-flex items-center gap-2 font-semibold transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cobalt-600)]/40 disabled:opacity-50 disabled:cursor-not-allowed",
                isPill ? "px-3.5 py-1.5 rounded-full text-xs" : "px-3.5 py-2 rounded-lg text-xs sm:text-sm",
                isObsidian
                  ? isActive
                    ? "text-white"
                    : "text-slate-300 hover:text-white"
                  : isActive
                    ? "text-white"
                    : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]",
                buttonClassName
              )}
            >
              {isActive && (
                <motion.span
                  layoutId={`active-pill-${instanceId}`}
                  transition={{ type: "spring", stiffness: 560, damping: 36 }}
                  className={cn(
                    "absolute inset-0 shadow-xs",
                    isObsidian
                      ? "bg-gradient-to-b from-[var(--cobalt-500)] to-[var(--cobalt-600)] border border-[var(--cobalt-500)]/50"
                      : "bg-[var(--obsidian-950)]",
                    isPill ? "rounded-full" : "rounded-lg"
                  )}
                />
              )}
              <span className="relative z-10 inline-flex items-center gap-2">
                {item.icon}
                {item.label}
              </span>
            </button>
          );
        })}
      </div>
    </LayoutGroup>
  );
}
