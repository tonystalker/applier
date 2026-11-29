"use client";

import { useState } from "react";
import { ArrowRight, Lock, Mail, ShieldCheck, Sparkles } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { VerifyAuthResponse } from "@/lib/types";

interface AuthGateProps {
  onAuthenticated: (auth: VerifyAuthResponse) => void;
  variant?: "standalone" | "hero";
}

export function AuthGate({ onAuthenticated, variant = "standalone" }: AuthGateProps) {
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<"email" | "verify">("email");
  const [devCodeHint, setDevCodeHint] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleRequestCode(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const resp = await apiClient.requestMagicLink(email.trim(), fullName.trim() || undefined);
      setDevCodeHint(resp.dev_code ?? null);
      if (resp.dev_code) {
        setCode(resp.dev_code);
      }
      setStep("verify");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not send verification code.");
    } finally {
      setBusy(false);
    }
  }

  async function handleVerify(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const auth = await apiClient.verifyMagicCode(email.trim(), code.trim());
      onAuthenticated(auth);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Verification failed.");
    } finally {
      setBusy(false);
    }
  }

  const cardContent = (
    <div
      id="sign-in"
      className={
        variant === "hero"
          ? "bg-white rounded-[22px] border border-[#e3e1dc] p-4 sm:p-5 shadow-[0_20px_50px_-15px_rgba(11,11,12,0.12)]"
          : "bg-white py-8 px-6 shadow-[0_20px_50px_-15px_rgba(11,11,12,0.1)] border border-[#ececec] rounded-[20px]"
      }
    >
      {step === "email" ? (
        <form onSubmit={handleRequestCode} className="space-y-3">
          <div className={variant === "hero" ? "grid grid-cols-1 sm:grid-cols-12 gap-2.5 items-end" : "space-y-4"}>
            <div className={variant === "hero" ? "sm:col-span-5" : ""}>
              <label
                htmlFor="auth-email"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Work or Personal Email
              </label>
              <input
                id="auth-email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="alex@builder.dev"
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3.5 py-2.5 text-sm text-[#0b0b0c] placeholder:text-[#8c8c96] focus:border-[#3064f2] focus:bg-white focus:outline-none transition"
              />
            </div>

            <div className={variant === "hero" ? "sm:col-span-4" : ""}>
              <label
                htmlFor="auth-name"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Full Name (optional)
              </label>
              <input
                id="auth-name"
                type="text"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder="Alex Rivera"
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3.5 py-2.5 text-sm text-[#0b0b0c] placeholder:text-[#8c8c96] focus:border-[#3064f2] focus:bg-white focus:outline-none transition"
              />
            </div>

            <div className={variant === "hero" ? "sm:col-span-3" : ""}>
              <button
                type="submit"
                disabled={busy}
                className="w-full btn-cobalt inline-flex justify-center items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50 cursor-pointer whitespace-nowrap"
              >
                {variant === "standalone" && <Mail className="w-4 h-4 shrink-0" />}
                <span>{busy ? "Sending..." : "Continue with Magic Code"}</span>
                {variant === "hero" && <ArrowRight className="w-3.5 h-3.5 shrink-0" />}
              </button>
            </div>
          </div>

          {error && (
            <p
              role="alert"
              className="text-xs font-medium text-[#b3261e] bg-[#fdecea] border border-[#b3261e]/15 rounded-xl px-3 py-2"
            >
              {error}
            </p>
          )}
        </form>
      ) : (
        <form onSubmit={handleVerify} className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-[#5c5c66]">
            <span>
              Enter the 6-digit sign-in code sent to{" "}
              <span className="font-semibold text-[#0b0b0c]">{email}</span>.
            </span>
            <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] text-xs font-semibold">
              <ShieldCheck className="w-3.5 h-3.5" />
              Single-use OTP
            </span>
          </div>

          {devCodeHint && (
            <div className="rounded-xl bg-[#feefc3] border border-[#8a5300]/20 px-3.5 py-2 text-xs text-[#8a5300]">
              Local dev code: <strong className="font-mono tracking-wider">{devCodeHint}</strong>
            </div>
          )}

          <div>
            <label
              htmlFor="auth-code"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
            >
              6-Digit Verification Code
            </label>
            <input
              id="auth-code"
              type="text"
              required
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
              className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3.5 py-2.5 text-sm font-mono tracking-[0.25em] text-[#0b0b0c] focus:border-[#3064f2] focus:bg-white focus:outline-none"
            />
          </div>

          {error && (
            <p
              role="alert"
              className="text-xs font-medium text-[#b3261e] bg-[#fdecea] border border-[#b3261e]/15 rounded-xl px-3 py-2"
            >
              {error}
            </p>
          )}

          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setStep("email")}
              className="px-4 py-2.5 rounded-xl border border-[#dcdad4] text-sm font-medium text-[#0b0b0c] hover:bg-[#f5f4f1] transition cursor-pointer"
            >
              Back
            </button>
            <button
              type="submit"
              disabled={busy}
              className="flex-1 btn-cobalt inline-flex justify-center items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50 cursor-pointer"
            >
              <Sparkles className="w-4 h-4" />
              {busy ? "Verifying..." : "Verify & Enter Workspace"}
            </button>
          </div>
        </form>
      )}

      <div className="mt-4 pt-3.5 border-t border-[#ececec] flex flex-wrap items-center justify-between gap-2 text-xs text-[#5c5c66]">
        <div className="flex items-center gap-1.5">
          <Lock className="w-3.5 h-3.5 text-[#137333] shrink-0" />
          <span>Fernet-encrypted OAuth</span>
        </div>
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5 text-[#137333] shrink-0" />
          <span>Minimal Gmail scopes</span>
        </div>
        <div className="flex items-center gap-1.5">
          <Sparkles className="w-3.5 h-3.5 text-[#3064f2] shrink-0" />
          <span>14-day anti-spam caps</span>
        </div>
      </div>
    </div>
  );

  if (variant === "hero") {
    return cardContent;
  }

  return (
    <div className="min-h-screen bg-[#f5f4f1] flex flex-col justify-center py-12 px-4 sm:px-6 lg:px-8">
      <div className="sm:mx-auto sm:w-full sm:max-w-lg">
        <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-white border border-[#ececec] text-[#0b0b0c] text-xs font-semibold mb-4 shadow-2xs">
          <span className="h-2 w-2 rounded-full bg-[#137333]" />
          Nothing sends without your approval
        </div>
        <h1 className="font-editorial text-4xl sm:text-5xl text-[#0b0b0c] leading-[1.06]">
          Outreach Copilot Trust Front-Door
        </h1>
        <p className="mt-3 text-sm text-[#5c5c66] leading-relaxed">
          Connect your Gmail with minimal scopes, switch between Job Hunt &amp; Product Marketing,
          customize playbooks, and pick iMessage, Slack, or Telegram as your daily copilot.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-lg">{cardContent}</div>
    </div>
  );
}
