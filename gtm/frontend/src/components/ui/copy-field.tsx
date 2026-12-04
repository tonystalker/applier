"use client";

import * as React from "react";
import { cn } from "@/lib/utils";

export interface CopyFieldProps {
  value: string;
  displayValue?: string;
  label?: string;
  variant?: "dark" | "stone";
  className?: string;
}

export function CopyField({
  value,
  displayValue,
  label = "Copy",
  variant = "dark",
  className,
}: CopyFieldProps) {
  const [copied, setCopied] = React.useState(false);
  const timerRef = React.useRef<number | null>(null);
  const mountedRef = React.useRef(true);

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  async function handleCopy() {
    try {
      await navigator.clipboard?.writeText(value);
    } catch {
      // Ignore clipboard errors in restricted contexts
    }
    if (!mountedRef.current) return;
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      if (mountedRef.current) {
        setCopied(false);
      }
      timerRef.current = null;
    }, 2000);
  }

  const isDark = variant === "dark";

  return (
    <div
      data-done={copied ? "true" : undefined}
      className={cn(
        "copy-field-root inline-flex max-w-full min-w-0 flex-wrap sm:flex-nowrap items-center justify-between gap-2 rounded-xl border px-3 py-1.5 transition",
        isDark
          ? "bg-[var(--obsidian-950)] border-[var(--obsidian-border)] text-white"
          : "bg-[var(--surface-stone)] border-[var(--border-subtle)] text-[var(--ink-primary)]",
        className
      )}
    >
      <span
        className={cn(
          "copy-field-text min-w-0 break-all font-mono text-sm sm:text-base font-bold tracking-wider select-all",
          isDark ? "text-[var(--gold-accent)]" : "text-[var(--ink-primary)]"
        )}
      >
        {displayValue ?? value}
      </span>

      <button
        type="button"
        onClick={() => void handleCopy()}
        aria-label={copied ? `Copied ${value}` : `${label} ${value}`}
        className={cn(
          "shrink-0 inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-semibold transition cursor-pointer",
          isDark
            ? "bg-white/10 hover:bg-white/15 text-white border border-white/10"
            : "bg-white hover:bg-[var(--stone-hover)] text-[var(--ink-primary)] border border-[var(--border-strong)]"
        )}
      >
        {/* Bencho morphing two-pages-to-check SVG */}
        <svg
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
          className="shrink-0"
        >
          <g className="cpy-pages">
            <rect
              x="2.5"
              y="2.5"
              width="7.5"
              height="9"
              rx="1.5"
              stroke="currentColor"
              strokeWidth="1.35"
              className="cpy-back"
            />
            <rect
              x="6"
              y="4.5"
              width="7.5"
              height="9"
              rx="1.5"
              fill={isDark ? "#080a0f" : "#ffffff"}
              stroke="currentColor"
              strokeWidth="1.35"
            />
          </g>
          <path
            d="M3.5 8.5L6.5 11.5L12.5 5"
            stroke={isDark ? "#6ee7b7" : "#137333"}
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
            pathLength={1}
            className="cpy-tick"
          />
        </svg>
        <span>{copied ? "Copied" : label}</span>
      </button>
    </div>
  );
}
