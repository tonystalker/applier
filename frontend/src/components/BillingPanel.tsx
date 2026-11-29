"use client";

import { useState } from "react";
import { Check, CreditCard, Shield } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { BillingSummaryResponse, PlanTier } from "@/lib/types";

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
      <div className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-[#0b0b0c] flex items-center gap-2 font-display">
            <CreditCard className="w-5 h-5 text-[#3064f2]" />
            Plan Entitlements &amp; Global Tax (Merchant of Record)
          </h2>
          <p className="text-sm text-[#5c5c66] mt-1">
            Current plan:{" "}
            <strong className="text-[#0b0b0c]">{billing.current_entitlement.name}</strong> (
            {billing.current_entitlement.daily_send_limit} Gmail sends/day). US sales tax &amp; EU
            VAT are handled automatically via{" "}
            {provider === "dodo" ? "Dodo Payments" : "Paddle"}.
          </p>
        </div>
        <div className="inline-flex items-center gap-1 rounded-xl bg-[#f5f4f1] border border-[#ececec] p-1">
          <button
            type="button"
            onClick={() => setProvider("dodo")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
              provider === "dodo"
                ? "bg-[#080a0f] text-white shadow-xs"
                : "text-[#5c5c66] hover:text-[#0b0b0c]"
            }`}
          >
            Dodo Payments
          </button>
          <button
            type="button"
            onClick={() => setProvider("paddle")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition cursor-pointer ${
              provider === "paddle"
                ? "bg-[#080a0f] text-white shadow-xs"
                : "text-[#5c5c66] hover:text-[#0b0b0c]"
            }`}
          >
            Paddle
          </button>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="rounded-2xl bg-[#fdecea] border border-[#b3261e]/15 px-4 py-3 text-sm font-medium text-[#b3261e]"
        >
          {errorMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {billing.plans.map((plan) => {
          const isCurrent = plan.tier === billing.current_entitlement.tier;
          const isFeaturedDark = plan.tier === "JOB_PRO" || plan.tier === "GROWTH";
          return (
            <div
              key={plan.tier}
              className={
                isFeaturedDark
                  ? `obsidian-card-elevated p-5 flex flex-col justify-between gap-4 text-white ${
                      isCurrent ? "border-[#f5c46b]/70 ring-1 ring-[#f5c46b]/40" : ""
                    }`
                  : `bg-white rounded-[20px] border p-5 shadow-2xs flex flex-col justify-between gap-4 ${
                      isCurrent ? "border-[#3064f2] ring-1 ring-[#3064f2]/40" : "border-[#ececec]"
                    }`
              }
            >
              <div>
                <div className="flex items-center justify-between gap-2">
                  <h3
                    className={`text-base font-semibold ${
                      isFeaturedDark ? "text-white" : "text-[#0b0b0c]"
                    }`}
                  >
                    {plan.name}
                  </h3>
                  {isCurrent ? (
                    <span
                      className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                        isFeaturedDark
                          ? "bg-[#f5c46b]/15 text-[#f5c46b] border border-[#f5c46b]/30"
                          : "bg-[#e6f4ea] text-[#137333]"
                      }`}
                    >
                      Current
                    </span>
                  ) : plan.tier === "JOB_PRO" ? (
                    <span className="px-2 py-0.5 rounded-full bg-[#f5c46b]/15 text-[#f5c46b] text-[11px] font-semibold">
                      Popular
                    </span>
                  ) : null}
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span
                    className={`text-2xl font-bold tabular-nums ${
                      isFeaturedDark ? "text-white" : "text-[#0b0b0c]"
                    }`}
                  >
                    {plan.price_display}
                  </span>
                  <span className={`text-xs ${isFeaturedDark ? "text-slate-400" : "text-[#5c5c66]"}`}>
                    / {plan.billing_interval}
                  </span>
                </div>
                <div
                  className={`mt-2 text-xs font-semibold tabular-nums ${
                    isFeaturedDark ? "text-[#b8c5ff]" : "text-[#3064f2]"
                  }`}
                >
                  {plan.daily_send_limit} sends/day • {plan.max_workspaces} workspace(s)
                </div>
                <ul
                  className={`mt-4 space-y-2 text-xs ${
                    isFeaturedDark ? "text-slate-300" : "text-[#5c5c66]"
                  }`}
                >
                  {plan.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-1.5">
                      <Check
                        className={`w-3.5 h-3.5 shrink-0 mt-0.5 ${
                          isFeaturedDark ? "text-[#b8c5ff]" : "text-[#137333]"
                        }`}
                      />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>

              {plan.tier !== "FREE" && !isCurrent ? (
                <button
                  type="button"
                  disabled={busyTier !== null}
                  onClick={() => handleCheckout(plan.tier)}
                  className="w-full btn-cobalt rounded-xl px-3 py-2 text-xs font-semibold text-white disabled:opacity-50 cursor-pointer"
                >
                  {busyTier === plan.tier ? "Creating checkout..." : `Upgrade to ${plan.name}`}
                </button>
              ) : (
                <div
                  className={`inline-flex items-center gap-1.5 text-xs ${
                    isFeaturedDark ? "text-slate-400" : "text-[#8c8c96]"
                  }`}
                >
                  <Shield className="w-3.5 h-3.5" />
                  {isCurrent ? "Active entitlement" : "Included starter tier"}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
