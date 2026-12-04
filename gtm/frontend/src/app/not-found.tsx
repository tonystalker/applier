import Link from "next/link";
import { ShieldCheck } from "lucide-react";

export default function NotFound() {
  return (
    <div className="min-h-screen bg-[var(--surface-stone)] text-[var(--ink-primary)] flex items-center justify-center px-4">
      <div className="max-w-md w-full rounded-2xl border border-[var(--border-subtle)] bg-white p-6 shadow-sm space-y-4 text-center">
        <div className="mx-auto h-10 w-10 rounded-xl bg-[var(--obsidian-950)] text-white inline-flex items-center justify-center">
          <ShieldCheck className="w-5 h-5 text-[var(--cobalt-tint)]" />
        </div>
        <h1 className="font-editorial text-3xl text-[var(--ink-primary)]">Page not found</h1>
        <p className="text-sm text-[var(--ink-secondary)]">
          The page you requested does not exist or has moved.
        </p>
        <div>
          <Link
            href="/"
            className="inline-flex items-center justify-center rounded-xl bg-[var(--obsidian-950)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 transition"
          >
            Back to GTM Outreach Copilot
          </Link>
        </div>
      </div>
    </div>
  );
}
