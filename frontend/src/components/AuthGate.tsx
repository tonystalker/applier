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

  const [showHeroName, setShowHeroName] = useState(false);

  async function handleRequestCode(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    const cleanedEmail = email.trim();
    if (!cleanedEmail) {
      setError("Please enter a valid work or personal email address.");
      return;
    }
    setBusy(true);
    try {
      const resp = await apiClient.requestMagicLink(cleanedEmail, fullName.trim() || undefined);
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
          ? "bg-white rounded-[24px] sm:rounded-[28px] border border-[#e3e1dc] p-3 sm:p-4 shadow-[0_20px_50px_-15px_rgba(11,11,12,0.12)] max-w-3xl"
          : "bg-white py-8 px-6 shadow-[0_20px_50px_-15px_rgba(11,11,12,0.1)] border border-[#ececec] rounded-[20px]"
      }
    >
      {step === "email" ? (
        <form onSubmit={handleRequestCode} className="space-y-3">
          {variant === "hero" ? (
            <div className="space-y-2.5">
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 rounded-2xl sm:rounded-full border border-[#dcdad4] bg-[#fafaf8] p-1.5 focus-within:border-[#3064f2] focus-within:bg-white focus-within:ring-4 focus-within:ring-[#3064f2]/10 transition">
                <label htmlFor="auth-email" className="sr-only">
                  Work or Personal Email
                </label>
                <div className="flex items-center gap-2.5 flex-1 min-w-0 px-3">
                  <Mail className="w-4 h-4 text-[#8c8c96] shrink-0" />
                  <input
                    id="auth-email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="you@company.com"
                    className="w-full min-w-0 bg-transparent py-2 text-sm text-[#0b0b0c] placeholder:text-[#8c8c96] focus:outline-none"
                  />
                </div>
                <button
                  type="submit"
                  disabled={busy}
                  className="btn-cobalt shrink-0 inline-flex justify-center items-center gap-1.5 rounded-xl sm:rounded-full px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-50 cursor-pointer whitespace-nowrap"
                >
                  <span>{busy ? "Sending..." : "Continue with Magic Code"}</span>
                  <ArrowRight className="w-3.5 h-3.5 shrink-0" />
                </button>
              </div>

              {showHeroName ? (
                <div className="flex flex-col sm:flex-row sm:items-center gap-2 px-1">
                  <label htmlFor="auth-name" className="sr-only">
                    Full Name (optional)
                  </label>
                  <input
                    id="auth-name"
                    type="text"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="Full Name (optional, e.g. Alex Rivera)"
                    className="flex-1 rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3.5 py-2 text-xs text-[#0b0b0c] placeholder:text-[#8c8c96] focus:border-[#3064f2] focus:bg-white focus:outline-none transition"
                  />
                  <button
                    type="button"
                    onClick={() => {
                      setShowHeroName(false);
                      setFullName("");
                    }}
                    className="text-[11px] font-medium text-[#5c5c66] hover:text-[#0b0b0c] self-start sm:self-auto px-2 py-1 cursor-pointer"
                  >
                    Hide
                  </button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 px-1.5 text-[11px] text-[#5c5c66]">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#f5f4f1] border border-[#ececec] font-medium text-[#0b0b0c]">
                      No password signup
                    </span>
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] font-medium">
                      Approval required
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowHeroName(true)}
                    className="text-[11px] font-medium text-[#3064f2] hover:underline cursor-pointer"
                  >
                    + Add full name
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-4">
              <div>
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
                  placeholder="you@company.com"
                  className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3.5 py-2.5 text-sm text-[#0b0b0c] placeholder:text-[#8c8c96] focus:border-[#3064f2] focus:bg-white focus:outline-none transition"
                />
              </div>

              <div>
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

              <button
                type="submit"
                disabled={busy}
                className="w-full btn-cobalt inline-flex justify-center items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50 cursor-pointer whitespace-nowrap"
              >
                <Mail className="w-4 h-4 shrink-0" />
                <span>{busy ? "Sending..." : "Continue with Magic Code"}</span>
              </button>
            </div>
          )}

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
              Single-use code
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
              onClick={() => {
                setError(null);
                setStep("email");
              }}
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

      <div className="mt-3.5 pt-3 border-t border-[#ececec] flex flex-wrap items-center justify-between gap-2 text-xs text-[#5c5c66]">
        <div className="flex items-center gap-1.5">
          <Lock className="w-3.5 h-3.5 text-[#137333] shrink-0" />
          <span>Encrypted email access</span>
        </div>
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5 text-[#137333] shrink-0" />
          <span>Minimal permissions</span>
        </div>
        <div className="flex items-center gap-1.5">
          <Sparkles className="w-3.5 h-3.5 text-[#3064f2] shrink-0" />
          <span>Built-in warm-up limits</span>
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
          Welcome to Outreach Copilot
        </h1>
        <p className="mt-3 text-sm text-[#5c5c66] leading-relaxed">
          Connect your Gmail safely, switch between Job Hunt &amp; Product Marketing,
          tailor your outreach playbooks, and pick iMessage, Slack, or Telegram as your daily copilot.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-lg">{cardContent}</div>
    </div>
  );
}
