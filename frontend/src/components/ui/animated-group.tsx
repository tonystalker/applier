"use client";

import * as React from "react";
import { motion, type Variants } from "motion/react";
import { cn } from "@/lib/utils";

export type AnimatedGroupPreset =
  | "fade"
  | "slide"
  | "scale"
  | "blur"
  | "blur-slide";

export interface AnimatedGroupProps {
  children: React.ReactNode;
  className?: string;
  itemClassName?: string;
  preset?: AnimatedGroupPreset;
  staggerDelay?: number;
}

const defaultContainerVariants = (staggerDelay: number): Variants => ({
  hidden: { opacity: 1 },
  visible: {
    opacity: 1,
    transition: {
      staggerChildren: staggerDelay,
    },
  },
});

const presetItemVariants: Record<AnimatedGroupPreset, Variants> = {
  fade: {
    hidden: { opacity: 0 },
    visible: { opacity: 1, transition: { duration: 0.35, ease: [0.22, 1, 0.36, 1] } },
  },
  slide: {
    hidden: { opacity: 0, y: 14 },
    visible: {
      opacity: 1,
      y: 0,
      transition: { duration: 0.4, ease: [0.22, 1, 0.36, 1] },
    },
  },
  scale: {
    hidden: { opacity: 0, scale: 0.95 },
    visible: {
      opacity: 1,
      scale: 1,
      transition: { duration: 0.35, ease: [0.22, 1, 0.36, 1] },
    },
  },
  blur: {
    hidden: { opacity: 0, filter: "blur(4px)" },
    visible: {
      opacity: 1,
      filter: "blur(0px)",
      transition: { duration: 0.4, ease: [0.22, 1, 0.36, 1] },
    },
  },
  "blur-slide": {
    hidden: { opacity: 0, filter: "blur(4px)", y: 12 },
    visible: {
      opacity: 1,
      filter: "blur(0px)",
      y: 0,
      transition: { duration: 0.42, ease: [0.22, 1, 0.36, 1] },
    },
  },
};

export function AnimatedGroup({
  children,
  className,
  itemClassName,
  preset = "slide",
  staggerDelay = 0.06,
}: AnimatedGroupProps) {
  const itemVariants = presetItemVariants[preset];
  const containerVariants = React.useMemo(
    () => defaultContainerVariants(staggerDelay),
    [staggerDelay]
  );

  return (
    <motion.div
      initial="hidden"
      animate="visible"
      variants={containerVariants}
      className={className}
    >
      {React.Children.map(children, (child, index) => (
        <motion.div
          key={React.isValidElement(child) && child.key != null ? child.key : index}
          variants={itemVariants}
          className={cn("h-full", itemClassName)}
        >
          {child}
        </motion.div>
      ))}
    </motion.div>
  );
}
