"use client";

import * as React from "react";
import { motion, type Transition, useInView, type UseInViewOptions, type Variant } from "motion/react";

export interface InViewProps {
  children: React.ReactNode;
  className?: string;
  variants?: {
    hidden: Variant;
    visible: Variant;
  };
  transition?: Transition;
  viewOptions?: UseInViewOptions;
  once?: boolean;
}

const defaultVariants = {
  hidden: { opacity: 0, y: 10 },
  visible: { opacity: 1, y: 0 },
};

export function InView({
  children,
  className,
  variants = defaultVariants,
  transition = { duration: 0.24, ease: [0.22, 1, 0.36, 1] },
  viewOptions = { margin: "0px 0px -24px 0px" },
  once = true,
}: InViewProps) {
  const ref = React.useRef<HTMLDivElement>(null);
  const isInView = useInView(ref, { ...viewOptions, once });
  const [noObserverFallback, setNoObserverFallback] = React.useState(false);

  React.useEffect(() => {
    if (typeof IntersectionObserver === "undefined") {
      setNoObserverFallback(true);
    }
  }, []);

  return (
    <motion.div
      ref={ref}
      className={className}
      initial="hidden"
      animate={noObserverFallback || isInView ? "visible" : "hidden"}
      variants={variants}
      transition={transition}
    >
      {children}
    </motion.div>
  );
}
