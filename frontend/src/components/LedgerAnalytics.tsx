"use client";

import { useState } from "react";
import { ExternalLink, Search } from "lucide-react";
import { formatPlanName, formatPlaybookTitle } from "@/lib/labels";
import type { LedgerResponse } from "@/lib/types";

interface LedgerAnalyticsProps {
  ledger: LedgerResponse;
  onFilterChange: (statusFilter: string, search: string) => Promise<void>;
}

const STATUS_BADGE: Record<string, string> = {
  REPLIED: "bg-[#e6f4ea] text-[#137333]",
  ACTIVE: "bg-[#192232] text-[#b8c5ff]",
  USER_HANDLING: "bg-[#e0f2fe] text-[#0369a1]",
  OOO_PAUSED: "bg-[#feefc3] text-[#8a5300]",
  BOUNCED: "bg-[#fdecea] text-[#b3261e]",
  COMPLETED: "bg-[#f5f4f1] text-[#5c5c66]",
  DRAFT_READY: "bg-[#ffd0c4]/50 text-[#0b0b0c]",
  RETRYING_CONTACT: "bg-[#feefc3] text-[#8a5300]",
};

const STATUS_LABELS: Record<string, string> = {
  REPLIED: "Replied",
  ACTIVE: "Active",
  USER_HANDLING: "You Replied",
  OOO_PAUSED: "OOO Paused",
  BOUNCED: "Bounced",
  COMPLETED: "Completed",
  DRAFT_READY: "Needs Approval",
  RETRYING_CONTACT: "Finding Contact",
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
        <div className="bg-white rounded-[20px] border border-[#ececec] p-4 shadow-2xs">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]">
            Reply Rate
          </div>
          <div className="text-2xl font-bold text-[#137333] mt-1 tabular-nums">
            {analytics.reply_rate_pct}%
          </div>
          <div className="text-xs text-[#5c5c66] mt-1 tabular-nums">
            {analytics.replied_count} founder replies
          </div>
        </div>
        <div className="bg-white rounded-[20px] border border-[#ececec] p-4 shadow-2xs">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]">
            Active Threads
          </div>
          <div className="text-2xl font-bold text-[#0b0b0c] mt-1 tabular-nums">
            {analytics.active_threads}
          </div>
          <div className="text-xs text-[#5c5c66] mt-1 tabular-nums">
            {analytics.sent_count} total sent leads
          </div>
        </div>
        <div className="bg-white rounded-[20px] border border-[#ececec] p-4 shadow-2xs">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]">
            Manual Takeovers
          </div>
          <div className="text-2xl font-bold text-[#3064f2] mt-1 tabular-nums">
            {analytics.user_handling_count}
          </div>
          <div className="text-xs text-[#5c5c66] mt-1">Auto follow-ups stopped</div>
        </div>
        <div className="bg-white rounded-[20px] border border-[#ececec] p-4 shadow-2xs">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]">
            OOO / Bounced
          </div>
          <div className="text-2xl font-bold text-[#8a5300] mt-1 tabular-nums">
            {analytics.ooo_paused_count} / {analytics.bounced_count}
          </div>
          <div className="text-xs text-[#5c5c66] mt-1">Auto-rescheduled &amp; recovered</div>
        </div>
        <div className="obsidian-card text-white p-4 col-span-2 lg:col-span-1">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[#b8c5ff]">
            Warm-Up Quota Today
          </div>
          <div className="text-2xl font-bold text-[#f5c46b] mt-1 tabular-nums">
            {warmup.sent_today + warmup.queued_today} / {warmup.effective_daily_limit}
          </div>
          <div className="text-xs text-slate-400 mt-1 tabular-nums">
            Day {warmup.warmup_day} • {formatPlanName(warmup.plan_tier)}
          </div>
        </div>
      </div>

      {playbookBreakdown.length > 0 && (
        <section className="obsidian-card text-white p-6 space-y-4">
          <div>
            <h2 className="text-lg font-semibold text-white font-display">
              Playbook A/B Reply Analytics
            </h2>
            <p className="text-sm text-slate-400">
              Per-playbook reply performance across sent outreach threads.
            </p>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {playbookBreakdown.map((pb) => (
              <div
                key={pb.slug}
                className="rounded-2xl border border-[#344054] bg-[#080a0f]/80 p-4 flex items-center justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-white truncate">{pb.name}</div>
                  <div className="text-xs text-[#b8c5ff] truncate mt-0.5">
                    {pb.reply_count} replies / {pb.sent_count} sent
                  </div>
                </div>
                <div className="text-right shrink-0">
                  <div className="text-lg font-bold text-[#f5c46b] tabular-nums">
                    {pb.reply_rate_pct}%
                  </div>
                  <div className="text-[11px] text-slate-400">reply rate</div>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-[#0b0b0c] font-display">
              Live Outreach Ledger
            </h2>
            <p className="text-sm text-[#5c5c66]">
              Verified contact source transparency, email thread status, and follow-up sequence
              step.
            </p>
          </div>
          <form onSubmit={handleFilterSubmit} className="flex flex-wrap gap-2">
            <div className="relative">
              <Search className="w-4 h-4 text-[#8c8c96] absolute left-3 top-2.5" />
              <input
                type="text"
                aria-label="Search company or contact"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search company or contact"
                className="pl-9 pr-3 py-2 rounded-xl border border-[#dcdad4] bg-[#fafaf8] text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                void onFilterChange(e.target.value, search);
              }}
              className="rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm"
            >
              <option value="">All Statuses</option>
              <option value="ACTIVE">Active</option>
              <option value="REPLIED">Replied</option>
              <option value="USER_HANDLING">You Replied</option>
              <option value="OOO_PAUSED">OOO Paused</option>
              <option value="BOUNCED">Bounced</option>
              <option value="COMPLETED">Completed</option>
              <option value="DRAFT_READY">Needs Approval</option>
              <option value="RETRYING_CONTACT">Finding Contact</option>
            </select>
            <button
              type="submit"
              className="rounded-xl bg-[#080a0f] px-3.5 py-2 text-sm font-semibold text-white hover:bg-[#192232] transition cursor-pointer"
            >
              Filter
            </button>
            {(statusFilter || search) && (
              <button
                type="button"
                onClick={() => {
                  setStatusFilter("");
                  setSearch("");
                  void onFilterChange("", "");
                }}
                className="rounded-xl border border-[#dcdad4] bg-white px-3 py-2 text-sm font-medium text-[#5c5c66] hover:text-[#0b0b0c] hover:bg-[#f5f4f1] transition cursor-pointer"
              >
                Clear
              </button>
            )}
          </form>
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-[#ececec] text-sm">
            <thead className="bg-[#f5f4f1] text-left text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]">
              <tr>
                <th className="px-4 py-3 rounded-l-xl">Startup</th>
                <th className="px-4 py-3">Verified Contact &amp; Source</th>
                <th className="px-4 py-3">Subject</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3 rounded-r-xl">Follow-Up</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#ececec]">
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-[#5c5c66]">
                    No applications matched yet. Complete onboarding to receive your first Morning
                    Drop.
                  </td>
                </tr>
              ) : (
                rows.map((row) => {
                  const statusKey = row.thread_status ?? row.lead_status;
                  const badgeClass =
                    STATUS_BADGE[statusKey] ?? "bg-[#f5f4f1] text-[#5c5c66]";
                  return (
                    <tr key={row.lead_id} className="hover:bg-[#fafaf8] transition">
                      <td className="px-4 py-3.5">
                        <div className="font-semibold text-[#0b0b0c]">{row.company_name}</div>
                        <div className="text-xs text-[#5c5c66]">{row.domain}</div>
                      </td>
                      <td className="px-4 py-3.5">
                        <div className="text-[#0b0b0c] font-medium">
                          {row.contact_name ?? "Pending lookup"}
                        </div>
                        <div className="text-xs text-[#5c5c66]">
                          {row.contact_email ?? "7-day verified retry"}
                        </div>
                        {row.email_source && /^https?:\/\//i.test(row.email_source) ? (
                          <a
                            href={row.email_source}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-xs text-[#3064f2] hover:underline mt-0.5"
                          >
                            Source <ExternalLink className="w-3 h-3" />
                          </a>
                        ) : row.email_source ? (
                          <span className="inline-block text-xs text-[#5c5c66] mt-0.5">
                            {row.email_source}
                          </span>
                        ) : null}
                      </td>
                      <td className="px-4 py-3.5 max-w-xs text-[#0b0b0c]">
                        <div className="truncate">{row.subject ?? "Awaiting your approval"}</div>
                        {row.email_type_slug && (
                          <div className="inline-block mt-1 px-2 py-0.5 rounded bg-[#f5f4f1] border border-[#ececec] text-[11px] font-medium text-[#5c5c66] truncate max-w-full">
                            {formatPlaybookTitle(row.email_type_slug)}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3.5">
                        <span
                          className={`inline-flex px-2.5 py-0.5 rounded-full text-xs font-semibold ${badgeClass}`}
                        >
                          {STATUS_LABELS[statusKey] ?? statusKey}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 text-[#5c5c66] tabular-nums">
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
