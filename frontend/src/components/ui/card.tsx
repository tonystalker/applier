import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const cardVariants = cva("rounded-[22px] transition", {
  variants: {
    variant: {
      light: "bg-white border border-[var(--border-subtle)] shadow-2xs",
      stone: "bg-[var(--surface-stone)] border border-[var(--border-subtle)]",
      obsidian: "obsidian-card text-white",
      obsidianElevated: "obsidian-card-elevated text-white",
    },
    hoverLift: {
      true: "card-lift",
      false: "",
    },
  },
  defaultVariants: {
    variant: "light",
    hoverLift: false,
  },
});

export interface CardProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof cardVariants> {}

export const Card = React.forwardRef<HTMLDivElement, CardProps>(
  ({ className, variant, hoverLift, ...props }, ref) => (
    <div
      ref={ref}
      className={cn(cardVariants({ variant, hoverLift, className }))}
      {...props}
    />
  )
);
Card.displayName = "Card";
