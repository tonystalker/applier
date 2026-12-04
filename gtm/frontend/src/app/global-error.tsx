"use client";

import { useEffect } from "react";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Root layout boundary error:", error.digest || error.message);
  }, [error]);

  return (
    <html lang="en">
      <body className="min-h-screen bg-[#f5f3ee] text-[#111318] flex items-center justify-center px-4 font-sans antialiased">
        <div className="max-w-md w-full rounded-2xl border border-[#e3dfd6] bg-white p-6 shadow-sm space-y-4">
          <h1 className="text-lg font-semibold">Application error</h1>
          <p className="text-sm text-[#575b66] leading-relaxed">
            An unexpected rendering issue occurred. Your workspace data and approvals remain safe.
          </p>
          <button
            type="button"
            onClick={() => reset()}
            className="inline-flex items-center justify-center rounded-xl bg-[#0b0b0c] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 transition cursor-pointer"
          >
            Reload application
          </button>
        </div>
      </body>
    </html>
  );
}
