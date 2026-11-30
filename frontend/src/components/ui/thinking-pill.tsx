"use client";

import * as React from "react";
import { AnimatePresence, motion } from "motion/react";
import { Check, Sparkles } from "lucide-react";
import { cn } from "@/lib/utils";

export interface ThinkingPillProps {
  steps?: string[];
  intervalMs?: number;
  className?: string;
}

const DEFAULT_STEPS = [
  "Distilling Proof Cards",
  "Verifying founder source",
  "Drafting 98-word note",
  "Ready for 1-tap approval",
];

export function ThinkingPill({
  steps = DEFAULT_STEPS,
  intervalMs = 2600,
  className,
}: ThinkingPillProps) {
  const stepsKey = steps.join("\0");
  const [prevStepsKey, setPrevStepsKey] = React.useState(stepsKey);
  const [index, setIndex] = React.useState(0);

  if (stepsKey !== prevStepsKey) {
    setPrevStepsKey(stepsKey);
    if (index !== 0) {
      setIndex(0);
    }
  }

  const count = steps.length;
  const safeIndex = count > 0 ? index % count : 0;
  const isComplete = count > 0 && safeIndex === count - 1;
  const safeInterval = Number.isFinite(intervalMs) && intervalMs > 0 ? intervalMs : 0;

  React.useEffect(() => {
    if (count <= 1 || safeInterval <= 0) return;
    const timer = window.setInterval(() => {
      setIndex((prev) => (prev + 1) % count);
    }, safeInterval);
    return () => window.clearInterval(timer);
  }, [count, safeInterval]);

  if (count === 0) return null;

  return (
    <button
      type="button"
      onClick={() => setIndex((prev) => (prev + 1) % count)}
      title="Click to cycle copilot pipeline stage"
      className={cn(
        "inline-flex items-center gap-2 rounded-full border border-[var(--obsidian-border)] bg-[var(--obsidian-950)]/90 px-3 py-1 text-[11px] font-medium text-slate-200 hover:border-[var(--cobalt-500)]/55 transition cursor-pointer",
        className
      )}
    >
      {isComplete ? (
        <span className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-emerald-500/20 text-emerald-300">
          <Check className="w-2.5 h-2.5" />
        </span>
      ) : (
        <motion.span
          animate={{ rotate: 360 }}
          transition={{ duration: 3.5, repeat: Infinity, ease: "linear" }}
          className="inline-flex h-4 w-4 items-center justify-center text-[var(--cobalt-tint)]"
        >
          <Sparkles className="w-3 h-3" />
        </motion.span>
      )}

      <span className="relative h-4 overflow-hidden inline-flex items-center">
        <AnimatePresence mode="popLayout" initial={false}>
          <motion.span
            key={`${safeIndex}-${steps[safeIndex]}`}
            initial={{ opacity: 0, y: 8, filter: "blur(2px)" }}
            animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
            exit={{ opacity: 0, y: -8, filter: "blur(2px)" }}
            transition={{ duration: 0.25, ease: [0.22, 1, 0.36, 1] }}
            className={cn(
              "whitespace-nowrap",
              isComplete ? "text-emerald-300" : "bencho-shimmer-dark"
            )}
          >
            {steps[safeIndex]}
          </motion.span>
        </AnimatePresence>
      </span>
    </button>
  );
}
