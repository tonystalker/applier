import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cobalt-600)]/40 disabled:pointer-events-none disabled:opacity-50 cursor-pointer",
  {
    variants: {
      variant: {
        primary: "btn-cobalt text-white",
        obsidian:
          "bg-[var(--obsidian-950)] text-white hover:bg-[var(--obsidian-850)] border border-[var(--obsidian-border)]",
        secondary:
          "bg-[var(--surface-stone)] text-[var(--ink-primary)] border border-[var(--border-subtle)] hover:bg-[var(--stone-hover)]",
        outline:
          "bg-white text-[var(--ink-primary)] border border-[var(--border-strong)] hover:bg-[var(--surface-stone)]",
        outlineDark:
          "bg-white/5 text-white border border-[var(--obsidian-border)] hover:bg-white/10",
        ghost:
          "bg-transparent text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-stone)]",
        cobaltOutline:
          "bg-white text-[var(--cobalt-600)] border border-[var(--cobalt-600)]/35 hover:bg-[var(--cobalt-600)]/[0.06]",
        danger:
          "bg-white text-[var(--danger-ink)] border border-[var(--danger-ink)]/25 hover:bg-[var(--danger-bg)]",
        imessage: "imessage-blue text-white hover:brightness-105 shadow-xs",
      },
      size: {
        sm: "rounded-lg px-3 py-1.5 text-xs",
        md: "rounded-xl px-4 py-2.5 text-xs sm:text-sm",
        lg: "rounded-xl px-5 py-2.5 text-sm",
        pill: "rounded-full px-5 py-2.5 text-sm",
        icon: "rounded-lg p-1.5",
      },
    },
    defaultVariants: {
      variant: "primary",
      size: "md",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, type = "button", ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        ref={ref}
        type={asChild ? undefined : type}
        className={cn(buttonVariants({ variant, size, className }))}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";
