"use client";

import * as React from "react";
import { motion, type Transition, useReducedMotionConfig } from "motion/react";
import { cn } from "@/lib/utils";

export interface BorderTrailProps {
  className?: string;
  size?: number;
  transition?: Transition;
  onAnimationComplete?: () => void;
  style?: React.CSSProperties;
}

const DEFAULT_TRAIL_TRANSITION: Transition = {
  repeat: Infinity,
  duration: 4,
  ease: "linear",
};

export function BorderTrail({
  className,
  size = 72,
  transition,
  onAnimationComplete,
  style,
}: BorderTrailProps) {
  const shouldReduceMotion = useReducedMotionConfig();

  if (shouldReduceMotion) {
    return (
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 rounded-[inherit] border border-[var(--cobalt-500)]/30"
      />
    );
  }

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 rounded-[inherit] border border-transparent [mask-clip:padding-box,border-box] [mask-composite:intersect] [mask-image:linear-gradient(transparent,transparent),linear-gradient(#000,#000)]"
    >
      <motion.div
        className={cn(
          "absolute aspect-square bg-gradient-to-r from-[var(--cobalt-500)] via-[var(--cobalt-tint)] to-[var(--gold-accent)]",
          className
        )}
        style={{
          width: size,
          offsetPath: `rect(0 auto auto 0 round ${size}px)`,
          ...style,
        }}
        animate={{
          offsetDistance: ["0%", "100%"],
        }}
        transition={transition || DEFAULT_TRAIL_TRANSITION}
        onAnimationComplete={onAnimationComplete}
      />
    </div>
  );
}
