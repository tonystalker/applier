"use client";

import { useState } from "react";
import { Check, CreditCard, Shield, Sparkles, X } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { BillingSummaryResponse, PlanEntitlement, PlanTier } from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { BorderTrail } from "./ui/border-trail";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { ContinuousTabs } from "./ui/continuous-tabs";
import { Spotlight } from "./ui/spotlight";

interface BillingPanelProps {
  token: string | null;
  billing: BillingSummaryResponse;
}

const CAPABILITY_ROWS: {
  key: keyof Pick<
    PlanEntitlement,
    | "gmail_send_enabled"
    | "followups_enabled"
    | "custom_playbooks_enabled"
    | "reply_prep_enabled"
    | "ab_analytics_enabled"
    | "slack_enabled"
    | "sendblue_enabled"
  >;
  label: string;
  hint: string;
}[] = [
  {
    key: "gmail_send_enabled",
    label: "Direct Gmail Dispatch",
    hint: "Send from your real Gmail (no shared burner domains)",
  },
  {
    key: "followups_enabled",
    label: "Day +3 / +7 / +12 Follow-Ups",
    hint: "Fresh case-study follow-ups that pause on reply or OOO",
  },
  {
    key: "reply_prep_enabled",
    label: "60-Second Reply Prep Briefs",
    hint: "Instant buyer context + 2 calendar-aware reply drafts",
  },
  {
    key: "custom_playbooks_enabled",
    label: "Custom Outreach Playbooks",
    hint: "Craft launch, beta-invite, and partnership templates",
  },
  {
    key: "ab_analytics_enabled",
    label: "Playbook A/B Reply Analytics",
    hint: "Live buyer reply attribution across GTM playbooks",
  },
  {
    key: "sendblue_enabled",
    label: "iMessage / RCS Copilot",
    hint: "Voice-first edits & 5-second mobile approvals",
  },
  {
    key: "slack_enabled",
    label: "Slack Copilot",
    hint: "Team-ready Slack triage cards & thread edits",
  },
];

export function BillingPanel({ token, billing }: BillingPanelProps) {
  const [provider, setProvider] = useState<"dodo" | "paddle">("dodo");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busyTier, setBusyTier] = useState<PlanTier | null>(null);

  const recommendedTier: PlanTier = "GROWTH";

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
      <Card
        variant="obsidianElevated"
        className="relative overflow-hidden p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        <Spotlight size={240} />
        <div className="relative z-10">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold flex items-center gap-2 font-display text-white">
              <CreditCard className="w-5 h-5 text-[var(--cobalt-tint)]" />
              Plans &amp; Billing
            </h2>
            <Badge variant="darkLavender">
              <Sparkles className="w-3 h-3" />
              GTM Offering Tiers
            </Badge>
          </div>
          <p className="text-sm mt-1 text-slate-300">
            Current plan: <strong className="text-white">{billing.current_entitlement.name}</strong>{" "}
            ({billing.current_entitlement.daily_send_limit} Gmail sends/day). US sales tax &amp; EU
            VAT are handled automatically at checkout.
          </p>
        </div>
        <div className="relative z-10">
          <ContinuousTabs
            variant="segmented"
            tone="obsidian"
            ariaLabel="Checkout partner"
            value={provider}
            onValueChange={setProvider}
            items={[
              { id: "dodo", label: "Dodo Payments" },
              { id: "paddle", label: "Paddle" },
            ]}
          />
        </div>
      </Card>

      {errorMessage && (
        <Alert variant="danger" role="alert">
          {errorMessage}
        </Alert>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {billing.plans.map((plan) => {
          const isCurrent = plan.tier === billing.current_entitlement.tier;
          const isRecommended = plan.tier === recommendedTier;
          const isFeaturedDark = plan.tier === "GROWTH";
          return (
            <Card
              key={plan.tier}
              variant={isFeaturedDark ? "obsidianElevated" : "light"}
              className={`relative overflow-hidden p-5 flex flex-col justify-between gap-4 ${
                isCurrent
                  ? isFeaturedDark
                    ? "border-[var(--gold-accent)]/70 ring-1 ring-[var(--gold-accent)]/40"
                    : "border-[var(--cobalt-600)] ring-1 ring-[var(--cobalt-600)]/40"
                  : isRecommended
                    ? "border-[var(--cobalt-500)]/70 ring-1 ring-[var(--cobalt-500)]/30"
                    : ""
              }`}
            >
              {isFeaturedDark && <Spotlight size={200} />}
              {isRecommended && <BorderTrail size={64} />}
              <div className="relative z-10">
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
                  ) : isRecommended ? (
                    <Badge variant="darkGold">Best for GTM</Badge>
                  ) : plan.tier === "WEEKLY_SPRINT" ? (
                    <Badge variant="neutral">Self-Serve</Badge>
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
                  className="relative z-10 w-full rounded-xl py-2"
                >
                  {busyTier === plan.tier ? "Creating checkout..." : `Upgrade to ${plan.name}`}
                </Button>
              ) : (
                <div
                  className={`relative z-10 inline-flex items-center gap-1.5 text-xs ${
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

      {/* GTM Service Capability Comparison Matrix */}
      {billing.plans.length > 0 && (
        <Card variant="obsidian" className="p-4 sm:p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-base font-semibold font-display text-white">
                Service Capabilities by Offering Level
              </h3>
              <p className="text-xs mt-0.5 text-slate-300">
                Compare buying-signal outreach quotas, A/B reply attribution, and multi-campaign
                workspaces.
              </p>
            </div>
            <span className="sm:hidden text-[11px] font-medium text-slate-400">
              Swipe table to compare plans
            </span>
          </div>
          <div className="overflow-x-auto no-scrollbar">
            <table className="min-w-[540px] w-full divide-y text-xs divide-white/10">
              <thead className="text-left text-[11px] font-semibold uppercase tracking-[0.06em] bg-[var(--obsidian-950)] text-slate-400">
                <tr>
                  <th className="sticky left-0 z-10 bg-[var(--obsidian-950)] px-3 sm:px-4 py-2.5 rounded-l-xl">
                    Service Capability
                  </th>
                  {billing.plans.map((p, idx) => (
                    <th
                      key={p.tier}
                      className={`px-3 sm:px-4 py-2.5 text-center whitespace-nowrap ${
                        idx === billing.plans.length - 1 ? "rounded-r-xl" : ""
                      }`}
                    >
                      {p.name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-white/10">
                <tr>
                  <td className="sticky left-0 z-10 bg-[var(--obsidian-900)] px-3 sm:px-4 py-2.5 font-medium text-white">
                    Daily Gmail Send Limit
                  </td>
                  {billing.plans.map((p) => (
                    <td
                      key={p.tier}
                      className="px-3 sm:px-4 py-2.5 text-center font-semibold tabular-nums text-white whitespace-nowrap"
                    >
                      {p.daily_send_limit}/day
                    </td>
                  ))}
                </tr>
                <tr>
                  <td className="sticky left-0 z-10 bg-[var(--obsidian-900)] px-3 sm:px-4 py-2.5 font-medium text-white">
                    Campaign Workspaces
                  </td>
                  {billing.plans.map((p) => (
                    <td
                      key={p.tier}
                      className="px-3 sm:px-4 py-2.5 text-center font-semibold tabular-nums text-white"
                    >
                      {p.max_workspaces}
                    </td>
                  ))}
                </tr>
                {CAPABILITY_ROWS.map((cap) => (
                  <tr key={cap.key}>
                    <td className="sticky left-0 z-10 bg-[var(--obsidian-900)] px-3 sm:px-4 py-2.5 min-w-[180px]">
                      <div className="font-medium text-white">{cap.label}</div>
                      <div className="text-[11px] text-slate-400">{cap.hint}</div>
                    </td>
                    {billing.plans.map((p) => (
                      <td key={p.tier} className="px-4 py-2.5 text-center">
                        {p[cap.key] ? (
                          <span className="inline-flex items-center justify-center w-5 h-5 rounded-full bg-emerald-500/20 text-emerald-300">
                            <Check className="w-3.5 h-3.5" />
                          </span>
                        ) : (
                          <span className="inline-flex items-center justify-center w-5 h-5 rounded-full bg-white/5 text-slate-500">
                            <X className="w-3.5 h-3.5" />
                          </span>
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
