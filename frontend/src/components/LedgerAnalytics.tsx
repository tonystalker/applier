"use client";

import { useState } from "react";
import { ExternalLink, Search } from "lucide-react";
import { formatPlanName, formatPlaybookTitle } from "@/lib/labels";
import type { LedgerResponse } from "@/lib/types";
import { AnimatedGroup } from "./ui/animated-group";
import { AnimatedNumber } from "./ui/animated-number";
import { Badge, type BadgeProps } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Input, Select } from "./ui/input";
import { Spotlight } from "./ui/spotlight";

interface LedgerAnalyticsProps {
  ledger: LedgerResponse;
  onFilterChange: (statusFilter: string, search: string) => Promise<void>;
}

const STATUS_BADGE_VARIANT: Record<string, BadgeProps["variant"]> = {
  REPLIED: "success",
  ACTIVE: "darkLavender",
  USER_HANDLING: "info",
  OOO_PAUSED: "warning",
  BOUNCED: "danger",
  COMPLETED: "neutral",
  DRAFT_READY: "peach",
  RETRYING_CONTACT: "warning",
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
      <AnimatedGroup preset="blur-slide" className="grid grid-cols-2 lg:grid-cols-5 gap-4">
        <Card className="p-4 h-full">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
            Reply Rate
          </div>
          <div className="text-2xl font-bold text-[var(--success-ink)] mt-1 tabular-nums">
            <AnimatedNumber
              value={analytics.reply_rate_pct}
              decimals={Number.isInteger(analytics.reply_rate_pct) ? 0 : 1}
              suffix="%"
            />
          </div>
          <div className="text-xs text-[var(--ink-secondary)] mt-1 tabular-nums">
            {analytics.replied_count} founder replies
          </div>
        </Card>
        <Card className="p-4 h-full">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
            Active Threads
          </div>
          <div className="text-2xl font-bold text-[var(--ink-primary)] mt-1 tabular-nums">
            <AnimatedNumber value={analytics.active_threads} />
          </div>
          <div className="text-xs text-[var(--ink-secondary)] mt-1 tabular-nums">
            {analytics.sent_count} total sent leads
          </div>
        </Card>
        <Card className="p-4 h-full">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
            Manual Takeovers
          </div>
          <div className="text-2xl font-bold text-[var(--cobalt-600)] mt-1 tabular-nums">
            <AnimatedNumber value={analytics.user_handling_count} />
          </div>
          <div className="text-xs text-[var(--ink-secondary)] mt-1">Auto follow-ups stopped</div>
        </Card>
        <Card className="p-4 h-full">
          <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
            OOO / Bounced
          </div>
          <div className="text-2xl font-bold text-[var(--warning-ink)] mt-1 tabular-nums">
            {analytics.ooo_paused_count} / {analytics.bounced_count}
          </div>
          <div className="text-xs text-[var(--ink-secondary)] mt-1">
            Auto-rescheduled &amp; recovered
          </div>
        </Card>
        <Card variant="obsidian" className="relative overflow-hidden p-4 col-span-2 lg:col-span-1 h-full">
          <Spotlight size={180} />
          <div className="relative z-10 text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--cobalt-tint)]">
            Warm-Up Quota Today
          </div>
          <div className="relative z-10 text-2xl font-bold text-[var(--gold-accent)] mt-1 tabular-nums">
            {warmup.sent_today + warmup.queued_today} / {warmup.effective_daily_limit}
          </div>
          <div className="relative z-10 text-xs text-slate-400 mt-1 tabular-nums">
            Day {warmup.warmup_day} • {formatPlanName(warmup.plan_tier)}
          </div>
        </Card>
      </AnimatedGroup>

      {playbookBreakdown.length > 0 && (
        <Card variant="obsidian" className="relative overflow-hidden p-6 space-y-4">
          <Spotlight size={260} />
          <div className="relative z-10">
            <h2 className="text-lg font-semibold text-white font-display">
              Playbook A/B Reply Analytics
            </h2>
            <p className="text-sm text-slate-400">
              Per-playbook reply performance across sent outreach threads.
            </p>
          </div>
          <div className="relative z-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {playbookBreakdown.map((pb) => (
              <div
                key={pb.slug}
                className="rounded-2xl border border-[var(--obsidian-border)] bg-[var(--obsidian-950)]/80 p-4 flex items-center justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-white truncate">{pb.name}</div>
                  <div className="text-xs text-[var(--cobalt-tint)] truncate mt-0.5">
                    {pb.reply_count} replies / {pb.sent_count} sent
                  </div>
                </div>
                <div className="text-right shrink-0">
                  <div className="text-lg font-bold text-[var(--gold-accent)] tabular-nums">
                    <AnimatedNumber
                      value={pb.reply_rate_pct}
                      decimals={Number.isInteger(pb.reply_rate_pct) ? 0 : 1}
                      suffix="%"
                    />
                  </div>
                  <div className="text-[11px] text-slate-400">reply rate</div>
                </div>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Card className="p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-[var(--ink-primary)] font-display">
              Live Outreach Ledger
            </h2>
            <p className="text-sm text-[var(--ink-secondary)]">
              Verified contact source transparency, email thread status, and follow-up sequence
              step.
            </p>
          </div>
          <form onSubmit={handleFilterSubmit} className="flex flex-wrap gap-2">
            <div className="relative">
              <Search className="w-4 h-4 text-[var(--ink-muted)] absolute left-3 top-2.5" />
              <Input
                type="text"
                aria-label="Search company or contact"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search company or contact"
                className="pl-9 pr-3 py-2 w-auto"
              />
            </div>
            <Select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                void onFilterChange(e.target.value, search);
              }}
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
            </Select>
            <Button type="submit" variant="obsidian" size="md">
              Filter
            </Button>
            {(statusFilter || search) && (
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  setStatusFilter("");
                  setSearch("");
                  void onFilterChange("", "");
                }}
              >
                Clear
              </Button>
            )}
          </form>
        </div>

        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-[var(--border-subtle)] text-sm">
            <thead className="bg-[var(--surface-stone)] text-left text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
              <tr>
                <th className="px-4 py-3 rounded-l-xl">Startup</th>
                <th className="px-4 py-3">Verified Contact &amp; Source</th>
                <th className="px-4 py-3">Subject</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3 rounded-r-xl">Follow-Up</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-[var(--ink-secondary)]">
                    No outreach leads matched yet. Complete onboarding to receive your first Morning
                    Drop.
                  </td>
                </tr>
              ) : (
                rows.map((row) => {
                  const statusKey = row.thread_status ?? row.lead_status;
                  const badgeVariant = STATUS_BADGE_VARIANT[statusKey] ?? "neutral";
                  return (
                    <tr key={row.lead_id} className="hover:bg-[var(--surface-input)] transition">
                      <td className="px-4 py-3.5">
                        <div className="font-semibold text-[var(--ink-primary)]">
                          {row.company_name}
                        </div>
                        <div className="text-xs text-[var(--ink-secondary)]">{row.domain}</div>
                      </td>
                      <td className="px-4 py-3.5">
                        <div className="text-[var(--ink-primary)] font-medium">
                          {row.contact_name ?? "Pending lookup"}
                        </div>
                        <div className="text-xs text-[var(--ink-secondary)]">
                          {row.contact_email ?? "7-day verified retry"}
                        </div>
                        {row.email_source && /^https?:\/\//i.test(row.email_source) ? (
                          <a
                            href={row.email_source}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-xs text-[var(--cobalt-600)] hover:underline mt-0.5"
                          >
                            Source <ExternalLink className="w-3 h-3" />
                          </a>
                        ) : row.email_source ? (
                          <span className="inline-block text-xs text-[var(--ink-secondary)] mt-0.5">
                            {row.email_source}
                          </span>
                        ) : null}
                      </td>
                      <td className="px-4 py-3.5 max-w-xs text-[var(--ink-primary)]">
                        <div className="truncate">{row.subject ?? "Awaiting your approval"}</div>
                        {row.email_type_slug && (
                          <Badge variant="neutral" className="mt-1 rounded truncate max-w-full">
                            {formatPlaybookTitle(row.email_type_slug)}
                          </Badge>
                        )}
                      </td>
                      <td className="px-4 py-3.5">
                        <Badge
                          variant={badgeVariant}
                          className={
                            statusKey === "ACTIVE"
                              ? "bg-[var(--obsidian-850)] text-[var(--cobalt-tint)] border-[var(--obsidian-border)]"
                              : undefined
                          }
                        >
                          {STATUS_LABELS[statusKey] ?? statusKey}
                        </Badge>
                      </td>
                      <td className="px-4 py-3.5 text-[var(--ink-secondary)] tabular-nums">
                        Step {row.followup_step}/3
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
