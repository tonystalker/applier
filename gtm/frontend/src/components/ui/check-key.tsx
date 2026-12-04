"use client";

import * as React from "react";
import { motion } from "motion/react";
import { cn } from "@/lib/utils";

export interface CheckKeyProps {
  id?: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  label: React.ReactNode;
  disabled?: boolean;
  className?: string;
}

export function CheckKey({
  id,
  checked,
  onCheckedChange,
  label,
  disabled = false,
  className,
}: CheckKeyProps) {
  const generatedId = React.useId();
  const inputId = id ?? generatedId;

  return (
    <label
      htmlFor={inputId}
      className={cn(
        "group inline-flex items-start gap-2.5 text-sm text-[var(--ink-secondary)] select-none",
        disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer",
        className
      )}
    >
      <input
        id={inputId}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onCheckedChange(e.target.checked)}
        className="sr-only peer"
      />
      <span
        aria-hidden="true"
        className={cn(
          "relative mt-0.5 h-[18px] w-[18px] shrink-0 rounded-[6px] border transition-colors inline-flex items-center justify-center",
          "peer-focus-visible:ring-2 peer-focus-visible:ring-[var(--cobalt-600)]/40",
          checked
            ? "border-[var(--obsidian-950)] bg-[var(--surface-stone)]"
            : "border-[var(--border-strong)] bg-[var(--surface-input)] group-hover:bg-[var(--stone-hover)]"
        )}
      >
        {/* Bencho center-out ink fill */}
        <motion.span
          initial={false}
          animate={{
            scale: checked ? 1 : 0.2,
            opacity: checked ? 1 : 0,
          }}
          transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
          className="absolute inset-0 rounded-[5px] bg-[var(--cobalt-600)]"
        />
        <svg
          width="12"
          height="12"
          viewBox="0 0 12 12"
          fill="none"
          className="relative z-10 text-white"
        >
          <motion.path
            d="M2.5 6.2L5 8.6L9.5 3.5"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
            initial={false}
            animate={{ pathLength: checked ? 1 : 0, opacity: checked ? 1 : 0 }}
            transition={{ duration: 0.22, delay: checked ? 0.05 : 0 }}
          />
        </svg>
      </span>
      <span className="leading-snug">{label}</span>
    </label>
  );
}
