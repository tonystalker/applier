"use client";

import * as React from "react";
import { motion, type SpringOptions, useSpring, useTransform } from "motion/react";
import { cn } from "@/lib/utils";

export interface SpotlightProps {
  className?: string;
  size?: number;
  springOptions?: SpringOptions;
}

const DEFAULT_SPOTLIGHT_SPRING: SpringOptions = {
  bounce: 0,
  stiffness: 220,
  damping: 28,
};

export function Spotlight({
  className,
  size = 240,
  springOptions = DEFAULT_SPOTLIGHT_SPRING,
}: SpotlightProps) {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const [isHovered, setIsHovered] = React.useState(false);
  const [parentElement, setParentElement] = React.useState<HTMLElement | null>(null);

  const mouseX = useSpring(0, springOptions);
  const mouseY = useSpring(0, springOptions);

  const spotlightLeft = useTransform(mouseX, (x) => `${x - size / 2}px`);
  const spotlightTop = useTransform(mouseY, (y) => `${y - size / 2}px`);

  React.useEffect(() => {
    const el = containerRef.current;
    const parent = el?.parentElement;
    if (!parent) return;

    const prevPosition = parent.style.position;
    const prevOverflow = parent.style.overflow;
    const computed = window.getComputedStyle(parent);

    let setPos = false;
    let setOverflow = false;
    if (computed.position === "static" && !prevPosition) {
      parent.style.position = "relative";
      setPos = true;
    }
    if (computed.overflow !== "hidden") {
      parent.style.overflow = "hidden";
      setOverflow = true;
    }

    setParentElement(parent);

    return () => {
      if (setPos) parent.style.position = prevPosition;
      if (setOverflow) parent.style.overflow = prevOverflow;
    };
  }, []);

  const handleMouseMove = React.useCallback(
    (event: MouseEvent) => {
      if (!parentElement) return;
      const { left, top } = parentElement.getBoundingClientRect();
      mouseX.set(event.clientX - left);
      mouseY.set(event.clientY - top);
    },
    [mouseX, mouseY, parentElement]
  );

  React.useEffect(() => {
    if (!parentElement) return;

    const abortController = new AbortController();

    parentElement.addEventListener("mousemove", handleMouseMove, {
      signal: abortController.signal,
    });
    parentElement.addEventListener("mouseenter", () => setIsHovered(true), {
      signal: abortController.signal,
    });
    parentElement.addEventListener("mouseleave", () => setIsHovered(false), {
      signal: abortController.signal,
    });

    return () => {
      abortController.abort();
    };
  }, [parentElement, handleMouseMove]);

  return (
    <motion.div
      ref={containerRef}
      aria-hidden="true"
      className={cn(
        "pointer-events-none absolute z-0 rounded-full bg-[radial-gradient(circle_at_center,var(--tw-gradient-stops),transparent_72%)] blur-2xl transition-opacity duration-300",
        "from-[var(--cobalt-500)]/20 via-[var(--cobalt-tint)]/10 to-transparent",
        isHovered ? "opacity-100" : "opacity-0",
        className
      )}
      style={{
        width: size,
        height: size,
        left: spotlightLeft,
        top: spotlightTop,
      }}
    />
  );
}
