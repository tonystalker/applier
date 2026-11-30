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

export function AnimatedNumber({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  className,
  springOptions = { stiffness: 120, damping: 20, mass: 0.8 },
}: AnimatedNumberProps) {
  const safeValue = Number.isFinite(value) ? value : 0;
  const spring = useSpring(safeValue, springOptions);
  const display = useTransform(spring, (current) => {
    const factor = 10 ** decimals;
    const rounded = Math.round(current * factor) / factor;
    const formatted =
      decimals > 0
        ? rounded.toFixed(decimals)
        : Math.round(rounded).toLocaleString("en-US");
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
