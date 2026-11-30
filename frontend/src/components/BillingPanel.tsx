"use client";

import { useState } from "react";
import { Check, CreditCard, Shield } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { BillingSummaryResponse, PlanTier } from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";

interface BillingPanelProps {
  token: string | null;
  billing: BillingSummaryResponse;
}

export function BillingPanel({ token, billing }: BillingPanelProps) {
  const [provider, setProvider] = useState<"dodo" | "paddle">("dodo");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busyTier, setBusyTier] = useState<PlanTier | null>(null);

  async function handleCheckout(tier: PlanTier) {
    setErrorMessage(null);
    setBusyTier(tier);
    try {
      const res = await apiClient.createCheckout(token, tier, provider);
      window.location.assign(res.checkout_url);
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not start checkout.");
      setBusyTier(null);
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-[var(--ink-primary)] flex items-center gap-2 font-display">
            <CreditCard className="w-5 h-5 text-[var(--cobalt-600)]" />
            Plans &amp; Billing
          </h2>
          <p className="text-sm text-[var(--ink-secondary)] mt-1">
            Current plan:{" "}
            <strong className="text-[var(--ink-primary)]">
              {billing.current_entitlement.name}
            </strong>{" "}
            ({billing.current_entitlement.daily_send_limit} Gmail sends/day). US sales tax &amp; EU
            VAT are handled automatically at checkout.
          </p>
        </div>
        <div
          className="inline-flex items-center gap-1 rounded-xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-1"
          role="group"
          aria-label="Checkout partner"
        >
          <button
            type="button"
            onClick={() => setProvider("dodo")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
              provider === "dodo"
                ? "bg-[var(--obsidian-950)] text-white shadow-xs"
                : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]"
            }`}
          >
            Dodo Payments
          </button>
          <button
            type="button"
            onClick={() => setProvider("paddle")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
              provider === "paddle"
                ? "bg-[var(--obsidian-950)] text-white shadow-xs"
                : "text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]"
            }`}
          >
            Paddle
          </button>
        </div>
      </Card>

      {errorMessage && (
        <Alert variant="danger" role="alert">
          {errorMessage}
        </Alert>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {billing.plans.map((plan) => {
          const isCurrent = plan.tier === billing.current_entitlement.tier;
          const isFeaturedDark = plan.tier === "JOB_PRO" || plan.tier === "GROWTH";
          return (
            <Card
              key={plan.tier}
              variant={isFeaturedDark ? "obsidianElevated" : "light"}
              className={`p-5 flex flex-col justify-between gap-4 ${
                isCurrent
                  ? isFeaturedDark
                    ? "border-[var(--gold-accent)]/70 ring-1 ring-[var(--gold-accent)]/40"
                    : "border-[var(--cobalt-600)] ring-1 ring-[var(--cobalt-600)]/40"
                  : ""
              }`}
            >
              <div>
                <div className="flex items-center justify-between gap-2">
                  <h3
                    className={`text-base font-semibold ${
                      isFeaturedDark ? "text-white" : "text-[var(--ink-primary)]"
                    }`}
                  >
                    {plan.name}
                  </h3>
                  {isCurrent ? (
                    <Badge variant={isFeaturedDark ? "darkGold" : "success"}>Current</Badge>
                  ) : plan.tier === "JOB_PRO" ? (
                    <Badge variant="darkGold">Popular</Badge>
                  ) : null}
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span
                    className={`text-2xl font-bold tabular-nums ${
                      isFeaturedDark ? "text-white" : "text-[var(--ink-primary)]"
                    }`}
                  >
                    {plan.price_display}
                  </span>
                  <span
                    className={`text-xs ${
                      isFeaturedDark ? "text-slate-400" : "text-[var(--ink-secondary)]"
                    }`}
                  >
                    / {plan.billing_interval}
                  </span>
                </div>
                <div
                  className={`mt-2 text-xs font-semibold tabular-nums ${
                    isFeaturedDark ? "text-[var(--cobalt-tint)]" : "text-[var(--cobalt-600)]"
                  }`}
                >
                  {plan.daily_send_limit} sends/day • {plan.max_workspaces} workspace(s)
                </div>
                <ul
                  className={`mt-4 space-y-2 text-xs ${
                    isFeaturedDark ? "text-slate-300" : "text-[var(--ink-secondary)]"
                  }`}
                >
                  {plan.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-1.5">
                      <Check
                        className={`w-3.5 h-3.5 shrink-0 mt-0.5 ${
                          isFeaturedDark
                            ? "text-[var(--cobalt-tint)]"
                            : "text-[var(--success-ink)]"
                        }`}
                      />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              {plan.tier !== "FREE" && !isCurrent ? (
                <Button
                  type="button"
                  size="sm"
                  disabled={busyTier !== null}
                  onClick={() => handleCheckout(plan.tier)}
                  className="w-full rounded-xl py-2"
                >
                  {busyTier === plan.tier ? "Creating checkout..." : `Upgrade to ${plan.name}`}
                </Button>
              ) : (
                <div
                  className={`inline-flex items-center gap-1.5 text-xs ${
                    isFeaturedDark ? "text-slate-400" : "text-[var(--ink-muted)]"
                  }`}
                >
                  <Shield className="w-3.5 h-3.5" />
                  {isCurrent ? "Current plan" : "Included free plan"}
                </div>
              )}
            </Card>
          );
        })}
      </div>
    </div>
  );
}
