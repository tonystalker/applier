"use client";

import { useState } from "react";
import { Check, CreditCard, Shield, Sparkles, X } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { BillingSummaryResponse, PlanEntitlement, PlanTier, WorkspaceMode } from "@/lib/types";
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
  workspaceMode?: WorkspaceMode;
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
  jobHint: string;
  gtmHint: string;
}[] = [
  {
    key: "gmail_send_enabled",
    label: "Direct Gmail Dispatch",
    jobHint: "Send from your real Gmail with 14-day warm-up",
    gtmHint: "Send from your real Gmail (no shared burner domains)",
  },
  {
    key: "followups_enabled",
    label: "Day +3 / +7 / +12 Follow-Ups",
    jobHint: "Automatic in-thread follow-ups with unused Proof Cards",
    gtmHint: "Fresh case-study follow-ups that pause on reply or OOO",
  },
  {
    key: "reply_prep_enabled",
    label: "60-Second Reply Prep Briefs",
    jobHint: "Instant founder intel + optional Calendar interview slots",
    gtmHint: "Instant buyer context + 2 calendar-aware reply drafts",
  },
  {
    key: "custom_playbooks_enabled",
    label: "Custom Outreach Playbooks",
    jobHint: "Tailor pitch word count, tone, and highlight hooks",
    gtmHint: "Craft launch, beta-invite, and partnership templates",
  },
  {
    key: "ab_analytics_enabled",
    label: "Playbook A/B Reply Analytics",
    jobHint: "Compare reply rates across pitch styles",
    gtmHint: "Live buyer reply attribution across GTM playbooks",
  },
  {
    key: "sendblue_enabled",
    label: "iMessage / RCS Copilot",
    jobHint: "Voice memos, resume PDF drops & 1-tap approvals",
    gtmHint: "Voice-first edits & 5-second mobile approvals",
  },
  {
    key: "slack_enabled",
    label: "Slack Copilot",
    jobHint: "Interactive Block Kit approval cards",
    gtmHint: "Team-ready Slack triage cards & thread edits",
  },
];

export function BillingPanel({
  token,
  billing,
  workspaceMode = "JOB_HUNT",
}: BillingPanelProps) {
  const [provider, setProvider] = useState<"dodo" | "paddle">("dodo");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busyTier, setBusyTier] = useState<PlanTier | null>(null);

  const isMarketing = workspaceMode === "PRODUCT_MARKETING";
  const recommendedTier: PlanTier = isMarketing ? "GROWTH" : "JOB_PRO";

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
        variant={isMarketing ? "obsidianElevated" : "light"}
        className="relative overflow-hidden p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4"
      >
        {isMarketing && <Spotlight size={240} />}
        <div className="relative z-10">
          <div className="flex flex-wrap items-center gap-2">
            <h2
              className={`text-lg font-semibold flex items-center gap-2 font-display ${
                isMarketing ? "text-white" : "text-[var(--ink-primary)]"
              }`}
            >
              <CreditCard
                className={`w-5 h-5 ${
                  isMarketing ? "text-[var(--cobalt-tint)]" : "text-[var(--cobalt-600)]"
                }`}
              />
              Plans &amp; Billing
            </h2>
            <Badge variant={isMarketing ? "darkLavender" : "peach"}>
              <Sparkles className="w-3 h-3" />
              {isMarketing ? "GTM Offering Tiers" : "Job Hunt Offering Tiers"}
            </Badge>
          </div>
          <p
            className={`text-sm mt-1 ${
              isMarketing ? "text-slate-300" : "text-[var(--ink-secondary)]"
            }`}
          >
            Current plan:{" "}
            <strong className={isMarketing ? "text-white" : "text-[var(--ink-primary)]"}>
              {billing.current_entitlement.name}
            </strong>{" "}
            ({billing.current_entitlement.daily_send_limit} Gmail sends/day). US sales tax &amp; EU
            VAT are handled automatically at checkout.
          </p>
        </div>
        <div className="relative z-10">
          <ContinuousTabs
            variant="segmented"
            tone={isMarketing ? "obsidian" : "light"}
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

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {billing.plans.map((plan) => {
          const isCurrent = plan.tier === billing.current_entitlement.tier;
          const isRecommended = plan.tier === recommendedTier;
          const isFeaturedDark = plan.tier === "JOB_PRO" || plan.tier === "GROWTH";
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
                    <Badge variant="darkGold">
                      {isMarketing ? "Best for GTM" : "Popular"}
                    </Badge>
                  ) : plan.tier === "WEEKLY_SPRINT" && !isMarketing ? (
                    <Badge variant="peach">Sprint Pass</Badge>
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

      {/* Mode-Aware Service Capability Comparison Matrix */}
      {billing.plans.length > 0 && (
        <Card
          variant={isMarketing ? "obsidian" : "light"}
          className="p-6 space-y-4"
        >
          <div>
            <h3
              className={`text-base font-semibold font-display ${
                isMarketing ? "text-white" : "text-[var(--ink-primary)]"
              }`}
            >
              Service Capabilities by Offering Level
            </h3>
            <p
              className={`text-xs mt-0.5 ${
                isMarketing ? "text-slate-300" : "text-[var(--ink-secondary)]"
              }`}
            >
              {isMarketing
                ? "Compare buying-signal outreach quotas, A/B reply attribution, and multi-campaign workspaces."
                : "Compare direct founder send quotas, automated follow-ups, custom playbooks, and Reply Prep Briefs."}
            </p>
          </div>
          <div className="overflow-x-auto">
            <table
              className={`min-w-full divide-y text-xs ${
                isMarketing ? "divide-white/10" : "divide-[var(--border-subtle)]"
              }`}
            >
              <thead
                className={`text-left text-[11px] font-semibold uppercase tracking-[0.06em] ${
                  isMarketing
                    ? "bg-[var(--obsidian-950)] text-slate-400"
                    : "bg-[var(--surface-stone)] text-[var(--ink-secondary)]"
                }`}
              >
                <tr>
                  <th className="px-4 py-2.5 rounded-l-xl">Service Capability</th>
                  {billing.plans.map((p, idx) => (
                    <th
                      key={p.tier}
                      className={`px-4 py-2.5 text-center ${
                        idx === billing.plans.length - 1 ? "rounded-r-xl" : ""
                      }`}
                    >
                      {p.name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody
                className={`divide-y ${
                  isMarketing ? "divide-white/10" : "divide-[var(--border-subtle)]"
                }`}
              >
                <tr>
                  <td
                    className={`px-4 py-2.5 font-medium ${
                      isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                    }`}
                  >
                    Daily Gmail Send Limit
                  </td>
                  {billing.plans.map((p) => (
                    <td
                      key={p.tier}
                      className={`px-4 py-2.5 text-center font-semibold tabular-nums ${
                        isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                      }`}
                    >
                      {p.daily_send_limit}/day
                    </td>
                  ))}
                </tr>
                <tr>
                  <td
                    className={`px-4 py-2.5 font-medium ${
                      isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                    }`}
                  >
                    Campaign Workspaces
                  </td>
                  {billing.plans.map((p) => (
                    <td
                      key={p.tier}
                      className={`px-4 py-2.5 text-center font-semibold tabular-nums ${
                        isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                      }`}
                    >
                      {p.max_workspaces}
                    </td>
                  ))}
                </tr>
                {CAPABILITY_ROWS.map((cap) => (
                  <tr key={cap.key}>
                    <td className="px-4 py-2.5">
                      <div
                        className={`font-medium ${
                          isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                        }`}
                      >
                        {cap.label}
                      </div>
                      <div
                        className={`text-[11px] ${
                          isMarketing ? "text-slate-400" : "text-[var(--ink-secondary)]"
                        }`}
                      >
                        {isMarketing ? cap.gtmHint : cap.jobHint}
                      </div>
                    </td>
                    {billing.plans.map((p) => (
                      <td key={p.tier} className="px-4 py-2.5 text-center">
                        {p[cap.key] ? (
                          <span
                            className={`inline-flex items-center justify-center w-5 h-5 rounded-full ${
                              isMarketing
                                ? "bg-emerald-500/20 text-emerald-300"
                                : "bg-[var(--success-bg)] text-[var(--success-ink)]"
                            }`}
                          >
                            <Check className="w-3.5 h-3.5" />
                          </span>
                        ) : (
                          <span
                            className={`inline-flex items-center justify-center w-5 h-5 rounded-full ${
                              isMarketing
                                ? "bg-white/5 text-slate-500"
                                : "bg-[var(--surface-stone)] text-[var(--ink-muted)]"
                            }`}
                          >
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
