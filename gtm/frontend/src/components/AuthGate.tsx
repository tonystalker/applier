"use client";

import { useState } from "react";
import { ArrowRight, Lock, Mail, ShieldCheck, Sparkles } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { VerifyAuthResponse } from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";

interface AuthGateProps {
  onAuthenticated: (auth: VerifyAuthResponse) => void;
  variant?: "standalone" | "hero";
  referralCode?: string | null;
  referralHeadline?: string | null;
}

export function AuthGate({
  onAuthenticated,
  variant = "standalone",
  referralCode = null,
  referralHeadline = null,
}: AuthGateProps) {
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
      const auth = referralCode
        ? await apiClient.verifyMagicCode(email.trim(), code.trim(), referralCode)
        : await apiClient.verifyMagicCode(email.trim(), code.trim());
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
          ? "bg-white rounded-[24px] sm:rounded-[28px] border border-[var(--border-subtle)] p-3 sm:p-4 shadow-[0_24px_60px_-18px_rgba(11,11,12,0.14)] max-w-3xl"
          : "bg-white py-8 px-6 shadow-[0_24px_60px_-18px_rgba(11,11,12,0.12)] border border-[var(--border-subtle)] rounded-[22px]"
      }
    >
      {referralCode && (
        <Alert variant="success" className="mb-3 py-2 text-xs">
          <span>
            Referral invite active (<strong className="font-mono">{referralCode}</strong>):{" "}
            {referralHeadline || "bonus free days will be credited when you verify."}
          </span>
        </Alert>
      )}
      {step === "email" ? (
        <form onSubmit={handleRequestCode} className="space-y-3">
          {variant === "hero" ? (
            <div className="space-y-2.5">
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 rounded-2xl sm:rounded-full border border-[var(--border-strong)] bg-[var(--surface-input)] p-1.5 focus-within:border-[var(--cobalt-600)] focus-within:bg-white focus-within:ring-4 focus-within:ring-[var(--cobalt-600)]/10 transition">
                <label htmlFor="auth-email" className="sr-only">
                  Work or Personal Email
                </label>
                <div className="flex items-center gap-2.5 flex-1 min-w-0 px-3">
                  <Mail className="w-4 h-4 text-[var(--ink-muted)] shrink-0" />
                  <input
                    id="auth-email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="you@company.com"
                    className="w-full min-w-0 bg-transparent py-2.5 sm:py-2 text-base sm:text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:outline-none"
                  />
                </div>
                <Button
                  type="submit"
                  disabled={busy}
                  size="pill"
                  className="w-full sm:w-auto min-h-11 sm:min-h-0 rounded-xl sm:rounded-full shrink-0"
                >
                  <span>{busy ? "Sending..." : "Continue with Magic Code"}</span>
                  <ArrowRight className="w-3.5 h-3.5 shrink-0" />
                </Button>
              </div>

              {showHeroName ? (
                <div className="flex flex-col sm:flex-row sm:items-center gap-2 px-1">
                  <label htmlFor="auth-name" className="sr-only">
                    Full Name (optional)
                  </label>
                  <Input
                    id="auth-name"
                    type="text"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="Full Name (optional, e.g. Alex Rivera)"
                    className="flex-1 text-xs"
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setShowHeroName(false);
                      setFullName("");
                    }}
                    className="self-start sm:self-auto text-[11px]"
                  >
                    Hide
                  </Button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 px-1.5 text-[11px] text-[var(--ink-secondary)]">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="neutral" className="text-[var(--ink-primary)]">
                      No password signup
                    </Badge>
                    <Badge variant="success">Approval required</Badge>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowHeroName(true)}
                    className="text-[11px] font-semibold text-[var(--cobalt-600)] hover:underline cursor-pointer"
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
                  className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
                >
                  Work or Personal Email
                </label>
                <Input
                  id="auth-email"
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@company.com"
                  className="mt-1.5 py-2.5"
                />
              </div>

              <div>
                <label
                  htmlFor="auth-name"
                  className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
                >
                  Full Name (optional)
                </label>
                <Input
                  id="auth-name"
                  type="text"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Alex Rivera"
                  className="mt-1.5 py-2.5"
                />
              </div>

              <Button type="submit" disabled={busy} className="w-full py-2.5">
                <Mail className="w-4 h-4 shrink-0" />
                <span>{busy ? "Sending..." : "Continue with Magic Code"}</span>
              </Button>
            </div>
          )}

          {error && (
            <Alert variant="danger" role="alert" className="py-2 text-xs">
              <span>{error}</span>
            </Alert>
          )}
        </form>
      ) : (
        <form onSubmit={handleVerify} className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-[var(--ink-secondary)]">
            <span>
              Enter the 6-digit sign-in code sent to{" "}
              <span className="font-semibold text-[var(--ink-primary)]">{email}</span>.
            </span>
            <Badge variant="success">
              <ShieldCheck className="w-3.5 h-3.5" />
              Single-use code
            </Badge>
          </div>

          {devCodeHint && (
            <Alert variant="warning" className="py-2 text-xs">
              <span>
                Local dev code:{" "}
                <strong className="font-mono tracking-wider">{devCodeHint}</strong>
              </span>
            </Alert>
          )}

          <div>
            <label
              htmlFor="auth-code"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
            >
              6-Digit Verification Code
            </label>
            <Input
              id="auth-code"
              type="text"
              required
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
              className="mt-1.5 py-2.5 font-mono tracking-[0.25em]"
            />
          </div>

          {error && (
            <Alert variant="danger" role="alert" className="py-2 text-xs">
              <span>{error}</span>
            </Alert>
          )}

          <div className="flex gap-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setError(null);
                setStep("email");
              }}
            >
              Back
            </Button>
            <Button type="submit" disabled={busy} className="flex-1 py-2.5">
              <Sparkles className="w-4 h-4" />
              {busy ? "Verifying..." : "Verify & Enter Workspace"}
            </Button>
          </div>
        </form>
      )}

      <div className="mt-3.5 pt-3 border-t border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--ink-secondary)]">
        <div className="flex items-center gap-1.5">
          <Lock className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0" />
          <span>Encrypted email access</span>
        </div>
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0" />
          <span>Minimal permissions</span>
        </div>
        <div className="flex items-center gap-1.5">
          <Sparkles className="w-3.5 h-3.5 text-[var(--cobalt-600)] shrink-0" />
          <span>Built-in warm-up limits</span>
        </div>
      </div>
    </div>
  );

  if (variant === "hero") {
    return cardContent;
  }

  return (
    <div className="min-h-screen bg-[var(--surface-stone)] flex flex-col justify-center py-12 px-4 sm:px-6 lg:px-8">
      <div className="sm:mx-auto sm:w-full sm:max-w-lg">
        <Badge variant="paper" className="mb-4 px-3 py-1 text-xs text-[var(--ink-primary)] shadow-2xs">
          <span className="h-2 w-2 rounded-full bg-[var(--success-ink)]" />
          Nothing sends without your approval
        </Badge>
        <h1 className="font-editorial text-4xl sm:text-5xl text-[var(--ink-primary)] leading-[1.06]">
          Welcome to GTM Outreach Copilot
        </h1>
        <p className="mt-3 text-sm text-[var(--ink-secondary)] leading-relaxed">
          Connect your Gmail safely, add your product docs and case studies, tailor your GTM
          outreach playbooks, and pick Slack, iMessage, or Telegram as your daily copilot.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-lg">{cardContent}</div>
    </div>
  );
}
