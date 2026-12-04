import * as React from "react";
import { cn } from "@/lib/utils";

const fieldBaseClass =
  "w-full min-h-10 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-input)] px-3.5 py-2 text-base sm:text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:border-[var(--cobalt-600)] focus:bg-white focus:outline-none focus:ring-3 focus:ring-[var(--cobalt-600)]/10 transition";

export const Input = React.forwardRef<
  HTMLInputElement,
  React.InputHTMLAttributes<HTMLInputElement>
>(({ className, ...props }, ref) => (
  <input ref={ref} className={cn(fieldBaseClass, className)} {...props} />
));
Input.displayName = "Input";

export const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement>
>(({ className, ...props }, ref) => (
  <textarea ref={ref} className={cn(fieldBaseClass, className)} {...props} />
));
Textarea.displayName = "Textarea";

export const Select = React.forwardRef<
  HTMLSelectElement,
  React.SelectHTMLAttributes<HTMLSelectElement>
>(({ className, ...props }, ref) => (
  <select ref={ref} className={cn(fieldBaseClass, "w-auto", className)} {...props} />
));
Select.displayName = "Select";
