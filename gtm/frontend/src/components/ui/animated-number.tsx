"use client";

import * as React from "react";
import { motion, type SpringOptions, useSpring, useTransform } from "motion/react";
import { cn } from "@/lib/utils";

export interface AnimatedNumberProps {
  value: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
  springOptions?: SpringOptions;
}

const DEFAULT_SPRING_OPTIONS: SpringOptions = {
  stiffness: 260,
  damping: 26,
  mass: 0.45,
};

export function AnimatedNumber({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  className,
  springOptions = DEFAULT_SPRING_OPTIONS,
}: AnimatedNumberProps) {
  const safeValue = Number.isFinite(value) ? value : 0;
  const safeDecimals = Number.isFinite(decimals)
    ? Math.max(0, Math.min(6, Math.trunc(decimals)))
    : 0;
  const spring = useSpring(safeValue, springOptions);
  const display = useTransform(spring, (current) => {
    const factor = 10 ** safeDecimals;
    const rounded = Math.round(current * factor) / factor;
    const clean = rounded === 0 ? 0 : rounded;
    const formatted =
      safeDecimals > 0
        ? clean.toFixed(safeDecimals)
        : Math.round(clean).toLocaleString("en-US");
    return `${prefix}${formatted}${suffix}`;
  });

  React.useEffect(() => {
    spring.set(safeValue);
  }, [spring, safeValue]);

  return (
    <motion.span className={cn("tabular-nums inline-block", className)}>
      {display}
    </motion.span>
  );
}
