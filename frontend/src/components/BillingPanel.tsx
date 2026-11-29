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
      <div className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900 flex items-center gap-2">
            <CreditCard className="w-5 h-5 text-indigo-600" />
            Plan Entitlements &amp; Global Tax (Merchant of Record)
          </h2>
          <p className="text-sm text-slate-600 mt-1">
            Current plan:{" "}
            <strong className="text-slate-900">{billing.current_entitlement.name}</strong> (
            {billing.current_entitlement.daily_send_limit} Gmail sends/day). US sales tax &amp; EU VAT
            are handled automatically via {provider === "dodo" ? "Dodo Payments" : "Paddle"}.
          </p>
        </div>
        <div className="inline-flex items-center gap-2 rounded-xl bg-slate-100 p-1">
          <button
            type="button"
            onClick={() => setProvider("dodo")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold ${
              provider === "dodo" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
            }`}
          >
            Dodo Payments
          </button>
          <button
            type="button"
            onClick={() => setProvider("paddle")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold ${
              provider === "paddle" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600"
            }`}
          >
            Paddle
          </button>
        </div>
      </div>

      {errorMessage && (
        <div role="alert" className="rounded-xl bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-700">
          {errorMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {billing.plans.map((plan) => {
          const isCurrent = plan.tier === billing.current_entitlement.tier;
          return (
            <div
              key={plan.tier}
              className={`bg-white rounded-2xl border p-5 shadow-xs flex flex-col justify-between gap-4 ${
                isCurrent ? "border-indigo-500 ring-1 ring-indigo-500" : "border-slate-200"
              }`}
            >
              <div>
                <div className="flex items-center justify-between">
                  <h3 className="text-base font-semibold text-slate-900">{plan.name}</h3>
                  {isCurrent && (
                    <span className="px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 text-[11px] font-semibold">
                      Current
                    </span>
                  )}
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-2xl font-bold text-slate-900">{plan.price_display}</span>
                  <span className="text-xs text-slate-500">/ {plan.billing_interval}</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-indigo-700">
                  {plan.daily_send_limit} sends/day • {plan.max_workspaces} workspace(s)
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-600">
                  {plan.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-1.5">
                      <Check className="w-3.5 h-3.5 text-emerald-600 shrink-0 mt-0.5" />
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
                  className="w-full rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  {busyTier === plan.tier ? "Creating checkout..." : `Upgrade to ${plan.name}`}
                </button>
              ) : (
                <div className="inline-flex items-center gap-1.5 text-xs text-slate-400">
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
