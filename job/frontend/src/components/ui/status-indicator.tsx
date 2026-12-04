"use client";

import * as React from "react";
import { cn } from "@/lib/utils";

export interface StatusIndicatorProps {
  state: "active" | "down" | "fixing" | "idle";
  label?: string;
  className?: string;
  size?: "sm" | "md" | "lg";
  labelClassName?: string;
}

const getStateColors = (state: StatusIndicatorProps["state"]) => {
  switch (state) {
    case "active":
      return { dot: "bg-emerald-500", ping: "bg-emerald-400" };
    case "down":
      return { dot: "bg-[var(--danger-ink)]", ping: "bg-rose-400" };
    case "fixing":
      return { dot: "bg-[var(--gold-accent)]", ping: "bg-amber-300" };
    case "idle":
    default:
      return { dot: "bg-slate-400", ping: "bg-slate-300" };
  }
};

const getSizeClasses = (size: StatusIndicatorProps["size"]) => {
  switch (size) {
    case "sm":
      return { dot: "h-2 w-2", ping: "h-2 w-2" };
    case "lg":
      return { dot: "h-3.5 w-3.5", ping: "h-3.5 w-3.5" };
    case "md":
    default:
      return { dot: "h-2.5 w-2.5", ping: "h-2.5 w-2.5" };
  }
};

export function StatusIndicator({
  state = "idle",
  label,
  className,
  size = "sm",
  labelClassName,
}: StatusIndicatorProps) {
  const shouldAnimate = state === "active" || state === "fixing" || state === "down";
  const colors = getStateColors(state);
  const sizeClasses = getSizeClasses(size);

  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <span className="relative inline-flex items-center justify-center shrink-0" aria-hidden="true">
        {shouldAnimate && (
          <span
            className={cn(
              "absolute inline-flex rounded-full opacity-70 animate-ping",
              sizeClasses.ping,
              colors.ping
            )}
          />
        )}
        <span className={cn("relative inline-flex rounded-full", sizeClasses.dot, colors.dot)} />
      </span>
      {label && (
        <span className={cn("text-xs font-medium text-[var(--ink-secondary)]", labelClassName)}>
          {label}
        </span>
      )}
    </span>
  );
}
