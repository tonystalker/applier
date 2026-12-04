import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const alertVariants = cva(
  "rounded-2xl border px-4 py-3 text-sm font-medium flex items-center justify-between gap-3",
  {
    variants: {
      variant: {
        success: "bg-[var(--success-bg)] border-[var(--success-ink)]/20 text-[var(--success-ink)]",
        warning: "bg-[var(--warning-bg)] border-[var(--warning-ink)]/20 text-[var(--warning-ink)]",
        danger: "bg-[var(--danger-bg)] border-[var(--danger-ink)]/20 text-[var(--danger-ink)]",
        info: "bg-[var(--info-bg)] border-[var(--info-ink)]/20 text-[var(--info-ink)]",
      },
    },
    defaultVariants: {
      variant: "info",
    },
  }
);

export interface AlertProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof alertVariants> {}

export function Alert({ className, variant, ...props }: AlertProps) {
  return <div className={cn(alertVariants({ variant }), className)} {...props} />;
}
