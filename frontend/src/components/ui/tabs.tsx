"use client";

import * as React from "react";
import * as TabsPrimitive from "@radix-ui/react-tabs";
import { motion } from "motion/react";
import { cn } from "@/lib/utils";

const TabsActivationContext = React.createContext<((value: string) => void) | undefined>(undefined);

export function Tabs({
  onValueChange,
  ...props
}: React.ComponentPropsWithoutRef<typeof TabsPrimitive.Root>) {
  return (
    <TabsActivationContext.Provider value={onValueChange}>
      <TabsPrimitive.Root onValueChange={onValueChange} {...props} />
    </TabsActivationContext.Provider>
  );
}

export const TabsList = React.forwardRef<
  React.ElementRef<typeof TabsPrimitive.List>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.List> & {
    tone?: "light" | "obsidian";
  }
>(({ className, tone = "light", ...props }, ref) => (
  <TabsPrimitive.List
    ref={ref}
    className={cn(
      "inline-flex flex-wrap items-center gap-1.5 rounded-2xl p-1.5",
      tone === "obsidian"
        ? "bg-[var(--obsidian-900)] border border-[var(--obsidian-border)]"
        : "bg-[var(--surface-stone)] border border-[var(--border-subtle)]",
      className
    )}
    {...props}
  />
));
TabsList.displayName = TabsPrimitive.List.displayName;

export const TabsTrigger = React.forwardRef<
  React.ElementRef<typeof TabsPrimitive.Trigger>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.Trigger> & {
    tone?: "light" | "obsidian";
  }
>(({ className, tone = "light", value, onClick, ...props }, ref) => {
  const activate = React.useContext(TabsActivationContext);
  return (
    <TabsPrimitive.Trigger
      ref={ref}
      value={value}
      onClick={(e) => {
        onClick?.(e);
        if (!e.defaultPrevented && activate) {
          activate(value);
        }
      }}
      className={cn(
        "px-3.5 py-2 rounded-xl text-xs font-semibold transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cobalt-500)]/50",
        tone === "obsidian"
          ? "text-slate-300 hover:text-white hover:bg-white/5 data-[state=active]:btn-cobalt data-[state=active]:text-white"
          : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] data-[state=active]:bg-[var(--obsidian-950)] data-[state=active]:text-white data-[state=active]:shadow-xs",
        className
      )}
      {...props}
    />
  );
});
TabsTrigger.displayName = TabsPrimitive.Trigger.displayName;

export const TabsContent = React.forwardRef<
  React.ElementRef<typeof TabsPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof TabsPrimitive.Content>
>(({ className, children, ...props }, ref) => (
  <TabsPrimitive.Content
    ref={ref}
    className={cn("focus-visible:outline-none", className)}
    {...props}
  >
    <motion.div
      initial={{ opacity: 0.92, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
    >
      {children}
    </motion.div>
  </TabsPrimitive.Content>
));
TabsContent.displayName = TabsPrimitive.Content.displayName;
