"use client";

import { useState } from "react";
import { ExternalLink, Search } from "lucide-react";
import type { LedgerResponse } from "@/lib/types";

interface LedgerAnalyticsProps {
  ledger: LedgerResponse;
  onFilterChange: (statusFilter: string, search: string) => Promise<void>;
}

const STATUS_BADGE: Record<string, string> = {
  REPLIED: "bg-emerald-100 text-emerald-800",
  ACTIVE: "bg-indigo-100 text-indigo-800",
  USER_HANDLING: "bg-sky-100 text-sky-800",
  OOO_PAUSED: "bg-amber-100 text-amber-800",
  BOUNCED: "bg-red-100 text-red-800",
  COMPLETED: "bg-slate-200 text-slate-800",
  DRAFT_READY: "bg-violet-100 text-violet-800",
  RETRYING_CONTACT: "bg-orange-100 text-orange-800",
};

export function LedgerAnalytics({ ledger, onFilterChange }: LedgerAnalyticsProps) {
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const { analytics, warmup, rows } = ledger;
  const playbookBreakdown = analytics.playbook_breakdown ?? [];

  async function handleFilterSubmit(e: React.FormEvent) {
    e.preventDefault();
    await onFilterChange(statusFilter, search);
  }

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Reply Rate</div>
          <div className="text-2xl font-bold text-emerald-600 mt-1">
            {analytics.reply_rate_pct}%
          </div>
          <div className="text-xs text-slate-500 mt-1">
            {analytics.replied_count} founder replies
          </div>
        </div>
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Active Threads</div>
          <div className="text-2xl font-bold text-slate-900 mt-1">
            {analytics.active_threads}
          </div>
          <div className="text-xs text-slate-500 mt-1">
            {analytics.sent_count} total sent leads
          </div>
        </div>
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">Manual Takeovers</div>
          <div className="text-2xl font-bold text-sky-700 mt-1">
            {analytics.user_handling_count}
          </div>
          <div className="text-xs text-slate-500 mt-1">Auto follow-ups stopped</div>
        </div>
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs">
          <div className="text-xs font-medium text-slate-500">OOO / Bounced</div>
          <div className="text-2xl font-bold text-amber-700 mt-1">
            {analytics.ooo_paused_count} / {analytics.bounced_count}
          </div>
          <div className="text-xs text-slate-500 mt-1">Auto-rescheduled &amp; recovered</div>
        </div>
        <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs col-span-2 lg:col-span-1">
          <div className="text-xs font-medium text-slate-500">Warm-Up Quota Today</div>
          <div className="text-2xl font-bold text-indigo-600 mt-1">
            {warmup.sent_today + warmup.queued_today} / {warmup.effective_daily_limit}
          </div>
          <div className="text-xs text-slate-500 mt-1">
            Day {warmup.warmup_day} • {warmup.plan_tier}
          </div>
        </div>
      </div>

      {playbookBreakdown.length > 0 && (
        <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-3">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">
              Playbook A/B Reply Analytics
            </h2>
            <p className="text-sm text-slate-600">
              Per-playbook reply performance across sent outreach threads.
            </p>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {playbookBreakdown.map((pb) => (
              <div
                key={pb.slug}
                className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 flex items-center justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-slate-900 truncate">{pb.name}</div>
                  <div className="text-xs text-slate-500 font-mono truncate">{pb.slug}</div>
                  <div className="text-xs text-slate-600 mt-1">
                    {pb.reply_count} replies / {pb.sent_count} sent
                  </div>
                </div>
                <div className="text-right shrink-0">
                  <div className="text-lg font-bold text-emerald-600">
                    {pb.reply_rate_pct}%
                  </div>
                  <div className="text-[11px] text-slate-500">reply rate</div>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">
              Live Application Ledger (Layer 3)
            </h2>
            <p className="text-sm text-slate-600">
              Verified contact source transparency, Gmail thread status, and follow-up sequence step.
            </p>
          </div>
          <form onSubmit={handleFilterSubmit} className="flex flex-wrap gap-2">
            <div className="relative">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search company or contact"
                className="pl-9 pr-3 py-2 rounded-lg border border-slate-300 text-sm"
              />
            </div>
            <select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                void onFilterChange(e.target.value, search);
              }}
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
            >
              <option value="">All Statuses</option>
              <option value="ACTIVE">ACTIVE</option>
              <option value="REPLIED">REPLIED</option>
              <option value="USER_HANDLING">USER_HANDLING</option>
              <option value="OOO_PAUSED">OOO_PAUSED</option>
              <option value="BOUNCED">BOUNCED</option>
              <option value="DRAFT_READY">DRAFT_READY</option>
              <option value="RETRYING_CONTACT">RETRYING_CONTACT</option>
            </select>
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-semibold text-white hover:bg-slate-800"
            >
              Filter
            </button>
          </form>
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-sm">
            <thead className="bg-slate-50 text-left text-xs font-semibold text-slate-600">
              <tr>
                <th className="px-4 py-3">Startup</th>
                <th className="px-4 py-3">Verified Contact &amp; Source</th>
                <th className="px-4 py-3">Subject</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Follow-Up</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-slate-500">
                    No applications matched yet. Complete onboarding to receive your first Morning Drop.
                  </td>
                </tr>
              ) : (
                rows.map((row) => {
                  const statusKey = row.thread_status ?? row.lead_status;
                  const badgeClass =
                    STATUS_BADGE[statusKey] ?? "bg-slate-100 text-slate-700";
                  return (
                    <tr key={row.lead_id} className="hover:bg-slate-50/60">
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-900">{row.company_name}</div>
                        <div className="text-xs text-slate-500">{row.domain}</div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="text-slate-900">
                          {row.contact_name ?? "Pending lookup"}
                        </div>
                        <div className="text-xs text-slate-500">
                          {row.contact_email ?? "7-day verified retry"}
                        </div>
                        {row.email_source && (
                          <a
                            href={row.email_source}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-xs text-indigo-600 hover:underline mt-0.5"
                          >
                            Source <ExternalLink className="w-3 h-3" />
                          </a>
                        )}
                      </td>
                      <td className="px-4 py-3 max-w-xs text-slate-700">
                        <div className="truncate">{row.subject ?? "Awaiting HITL approval"}</div>
                        {row.email_type_slug && (
                          <div className="text-[11px] font-mono text-slate-500 truncate mt-0.5">
                            {row.email_type_slug}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-semibold ${badgeClass}`}
                        >
                          {statusKey}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-700">
                        Step {row.followup_step}/3
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
