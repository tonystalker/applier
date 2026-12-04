"use client";

import Link from "next/link";
import { useEffect } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Application boundary error:", error.digest || error.message);
  }, [error]);

  return (
    <div className="min-h-screen bg-[var(--surface-stone)] text-[var(--ink-primary)] flex items-center justify-center px-4">
      <div className="max-w-md w-full rounded-2xl border border-[var(--border-subtle)] bg-white p-6 shadow-sm space-y-4">
        <div className="inline-flex items-center gap-2 text-sm font-semibold text-amber-700">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>Something went wrong</span>
        </div>
        <p className="text-sm text-[var(--ink-secondary)] leading-relaxed">
          We hit an unexpected rendering issue. Your workspace data and approvals remain intact.
        </p>
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => reset()}
            className="inline-flex items-center gap-2 rounded-xl bg-[var(--obsidian-950)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 transition cursor-pointer"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            Try again
          </button>
          <Link
            href="/"
            className="text-xs font-medium text-[var(--cobalt-600)] hover:underline"
          >
            Return home
          </Link>
        </div>
      </div>
    </div>
  );
}
