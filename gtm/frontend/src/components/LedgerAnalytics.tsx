"use client";

import { useEffect, useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Mail,
  Paperclip,
  Search,
  Share2,
  Sparkles,
  X,
} from "lucide-react";
import { ApiError, apiClient } from "@/lib/api";
import { formatPlanName, formatPlaybookTitle } from "@/lib/labels";
import type {
  LedgerResponse,
  LedgerRow,
  ReplyReceiptResponse,
  ThreadDetailResponse,
} from "@/lib/types";
import { Alert } from "./ui/alert";
import { AnimatedGroup } from "./ui/animated-group";
import { AnimatedNumber } from "./ui/animated-number";
import { Badge, type BadgeProps } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Input, Select } from "./ui/input";
import { Spotlight } from "./ui/spotlight";

interface LedgerAnalyticsProps {
  ledger: LedgerResponse;
  onFilterChange: (statusFilter: string, search: string, dueNow?: boolean) => Promise<void>;
  token?: string | null;
  onRefresh?: () => Promise<void>;
  triagePreset?: {
    key: number;
    statusFilter: string;
    dueNow: boolean;
  } | null;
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

const MS_PER_DAY = 86_400_000;

function formatRelativeDays(iso: string | null | undefined, nowMs: number): {
  relative: string;
  exactDate: string;
} | null {
  if (!iso) return null;
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return null;

  const sentDate = new Date(parsed);
  const nowDate = new Date(nowMs);
  const sentDayUtc = Date.UTC(sentDate.getFullYear(), sentDate.getMonth(), sentDate.getDate());
  const nowDayUtc = Date.UTC(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate());
  const diffDays = Math.max(0, Math.round((nowDayUtc - sentDayUtc) / MS_PER_DAY));
  const exactDate = sentDate.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });

  if (diffDays === 0) {
    return { relative: "Sent today", exactDate };
  }
  if (diffDays === 1) {
    return { relative: "Sent 1 day ago", exactDate };
  }
  return { relative: `Sent ${diffDays} days ago`, exactDate };
}

interface FollowupTimingInfo {
  label: string;
  detail: string | null;
  variant: BadgeProps["variant"];
  dueNow: boolean;
}

function getFollowupTiming(row: LedgerRow, nowMs: number): FollowupTimingInfo {
  const statusKey = row.thread_status ?? row.lead_status;

  if (statusKey === "REPLIED") {
    return {
      label: "Replied (stopped)",
      detail: "Auto follow-ups halted",
      variant: "success",
      dueNow: false,
    };
  }
  if (statusKey === "USER_HANDLING") {
    return {
      label: "You replied (paused)",
      detail: "Manual thread active",
      variant: "info",
      dueNow: false,
    };
  }
  if (statusKey === "COMPLETED") {
    return {
      label: "Sequence complete",
      detail: null,
      variant: "neutral",
      dueNow: false,
    };
  }
  if (statusKey === "BOUNCED") {
    return {
      label: "Bounced (recovering)",
      detail: "Routing to verified contact",
      variant: "danger",
      dueNow: false,
    };
  }
  if (statusKey === "OOO_PAUSED") {
    const returnLabel = row.ooo_return_date
      ? new Date(row.ooo_return_date).toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
        })
      : null;
    return {
      label: returnLabel ? `OOO until ${returnLabel}` : "OOO paused",
      detail: "Resumes after return",
      variant: "warning",
      dueNow: false,
    };
  }
  if (statusKey === "DRAFT_READY") {
    return {
      label: "Needs your approval",
      detail: "Waiting in copilot chat",
      variant: "peach",
      dueNow: false,
    };
  }
  if (statusKey === "RETRYING_CONTACT") {
    return {
      label: "Finding contact",
      detail: "7-day verified retry",
      variant: "neutral",
      dueNow: false,
    };
  }

  if (row.next_followup_at) {
    const dueMs = Date.parse(row.next_followup_at);
    if (!Number.isNaN(dueMs)) {
      const remainingMs = dueMs - nowMs;
      const dueDateLabel = new Date(dueMs).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      });
      if (remainingMs <= 0) {
        return {
          label: "Follow-up due now",
          detail: `Scheduled ${dueDateLabel}`,
          variant: "warning",
          dueNow: true,
        };
      }
      const hoursLeft = Math.ceil(remainingMs / 3_600_000);
      if (hoursLeft < 24) {
        return {
          label: `Due in ${hoursLeft}h`,
          detail: dueDateLabel,
          variant: "info",
          dueNow: false,
        };
      }
      const daysLeft = Math.ceil(remainingMs / MS_PER_DAY);
      return {
        label: daysLeft === 1 ? "Due tomorrow" : `Due in ${daysLeft}d`,
        detail: dueDateLabel,
        variant: "neutral",
        dueNow: false,
      };
    }
  }

  return {
    label: row.followup_step >= 3 ? "Max steps sent" : "Scheduled",
    detail: null,
    variant: "neutral",
    dueNow: false,
  };
}

function stepLabel(step: number): string {
  return step === 0 ? "Initial Outreach (Day 0)" : `Follow-Up #${step}`;
}

export function LedgerAnalytics({
  ledger,
  onFilterChange,
  token = null,
  onRefresh,
  triagePreset = null,
}: LedgerAnalyticsProps) {
  const [statusFilter, setStatusFilter] = useState(triagePreset?.statusFilter ?? "");
  const [search, setSearch] = useState("");
  const [onlyDueNow, setOnlyDueNow] = useState(triagePreset?.dueNow ?? false);

  const [selectedLead, setSelectedLead] = useState<LedgerRow | null>(null);
  const [threadDetail, setThreadDetail] = useState<ThreadDetailResponse | null>(null);
  const [threadLoading, setThreadLoading] = useState(false);
  const [threadError, setThreadError] = useState<string | null>(null);
  const [completingThread, setCompletingThread] = useState(false);
  const [copiedEmailId, setCopiedEmailId] = useState<string | null>(null);
  const [receiptPreview, setReceiptPreview] = useState<ReplyReceiptResponse | null>(null);
  const [receiptLoading, setReceiptLoading] = useState(false);
  const [copiedReceiptPost, setCopiedReceiptPost] = useState(false);
  const [receiptError, setReceiptError] = useState<string | null>(null);

  const threadRequestSeqRef = useRef(0);
  const copyTimerRef = useRef<number | null>(null);

  const { analytics, warmup, rows } = ledger;
  const playbookBreakdown = analytics.playbook_breakdown ?? [];

  // Refresh relative day/countdown labels every minute without impure Date.now() during render.
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 60_000);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    return () => {
      threadRequestSeqRef.current += 1;
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!triagePreset) return;
    setStatusFilter(triagePreset.statusFilter);
    setOnlyDueNow(triagePreset.dueNow);
  }, [triagePreset]);

  const computedDueCount = rows.filter((row) => getFollowupTiming(row, nowMs).dueNow).length;
  const followupsDueCount = Math.max(analytics.followups_due_count ?? 0, computedDueCount);

  const displayedRows = onlyDueNow
    ? rows.filter((row) => getFollowupTiming(row, nowMs).dueNow)
    : rows;

  function closeModal() {
    threadRequestSeqRef.current += 1;
    setSelectedLead(null);
    setThreadDetail(null);
    setThreadLoading(false);
    setThreadError(null);
  }

  useEffect(() => {
    if (!selectedLead) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        closeModal();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedLead]);

  async function handleFilterSubmit(e: React.FormEvent) {
    e.preventDefault();
    await onFilterChange(statusFilter, search, onlyDueNow);
  }

  async function handleQuickFilter(nextStatus: string, dueNowMode = false) {
    setOnlyDueNow(dueNowMode);
    setStatusFilter(nextStatus);
    await onFilterChange(nextStatus, search, dueNowMode);
  }

  async function handleOpenRow(row: LedgerRow) {
    const requestSeq = ++threadRequestSeqRef.current;
    setSelectedLead(row);
    setThreadDetail(null);
    setThreadError(null);

    if (!row.thread_id) {
      setThreadLoading(false);
      return;
    }

    setThreadLoading(true);
    try {
      const detail = await apiClient.getLedgerThread(token, row.thread_id);
      if (requestSeq !== threadRequestSeqRef.current) return;
      setThreadDetail(detail);
    } catch (err) {
      if (requestSeq !== threadRequestSeqRef.current) return;
      setThreadError(
        err instanceof ApiError
          ? err.message
          : "Could not load sent email history for this thread."
      );
    } finally {
      if (requestSeq === threadRequestSeqRef.current) {
        setThreadLoading(false);
      }
    }
  }

  async function handleMarkComplete() {
    if (!threadDetail) return;
    setCompletingThread(true);
    setThreadError(null);
    try {
      await apiClient.completeLedgerThread(token, threadDetail.thread_id);
      setThreadDetail((prev) =>
        prev
          ? {
              ...prev,
              status: "COMPLETED",
              next_followup_at: null,
            }
          : null
      );
      setSelectedLead((prev) =>
        prev
          ? {
              ...prev,
              thread_status: "COMPLETED",
              next_followup_at: null,
            }
          : null
      );
      if (onRefresh) {
        await onRefresh();
      } else {
        await onFilterChange(statusFilter, search, onlyDueNow);
      }
    } catch (err) {
      setThreadError(
        err instanceof ApiError ? err.message : "Could not mark sequence complete."
      );
    } finally {
      setCompletingThread(false);
    }
  }

  async function handleOpenReplyReceipt() {
    setReceiptError(null);
    setReceiptLoading(true);
    try {
      const res = await apiClient.getReplyReceipt(token ?? null, 30);
      setReceiptPreview(res);
    } catch {
      setReceiptPreview(null);
      setReceiptError("Could not generate Reply Receipt right now.");
    } finally {
      setReceiptLoading(false);
    }
  }

  async function handleCopyReceiptPost() {
    if (!receiptPreview) return;
    try {
      await navigator.clipboard.writeText(receiptPreview.receipt.share_text);
      setCopiedReceiptPost(true);
      window.setTimeout(() => setCopiedReceiptPost(false), 1800);
    } catch {
      // ignore clipboard errors in non-secure test env
    }
  }

  async function handleDownloadReceiptSvg() {
    setReceiptError(null);
    try {
      const headers: Record<string, string> = {};
      if (token) headers.Authorization = `Bearer ${token}`;
      const res = await fetch(apiClient.getReplyReceiptSvgUrl(30), {
        headers,
        credentials: "include",
      });
      if (!res.ok) throw new Error("Failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "reply-receipt.svg";
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setReceiptError("Could not download Reply Receipt card.");
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-[var(--ink-secondary)]">
          Live outreach metrics and anonymized performance receipts
        </span>
        <Button
          type="button"
          variant="cobaltOutline"
          size="sm"
          disabled={receiptLoading}
          onClick={handleOpenReplyReceipt}
          className="rounded-xl"
        >
          <Share2 className="w-3.5 h-3.5" />
          {receiptLoading ? "Generating..." : "Share Reply Receipt"}
        </Button>
      </div>

      {receiptError && (
        <Alert variant="danger" role="alert">
          {receiptError}
        </Alert>
      )}

      {receiptPreview && (
        <Card variant="obsidianElevated" className="relative overflow-hidden p-5 text-white space-y-3">
          <Spotlight size={220} />
          <div className="relative z-10 flex flex-wrap items-center justify-between gap-2">
            <div className="text-base font-bold font-display">
              {receiptPreview.receipt.headline}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" size="sm" onClick={handleCopyReceiptPost} className="rounded-xl">
                {copiedReceiptPost ? (
                  <Check className="w-3.5 h-3.5" />
                ) : (
                  <Copy className="w-3.5 h-3.5" />
                )}
                {copiedReceiptPost ? "Copied" : "Copy Share Post"}
              </Button>
              <Button
                type="button"
                variant="outlineDark"
                size="sm"
                onClick={handleDownloadReceiptSvg}
                className="rounded-xl"
              >
                <Download className="w-3.5 h-3.5" />
                Card SVG
              </Button>
              <button
                type="button"
                aria-label="Close reply receipt"
                onClick={() => setReceiptPreview(null)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-white cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>
          <p className="relative z-10 text-xs text-slate-300">{receiptPreview.receipt.share_text}</p>
        </Card>
      )}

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
            {analytics.replied_count} buyer replies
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
            {followupsDueCount > 0 ? "Follow-Ups Due" : "Manual Takeovers"}
          </div>
          <div
            className={`text-2xl font-bold mt-1 tabular-nums ${
              followupsDueCount > 0 ? "text-[var(--warning-ink)]" : "text-[var(--cobalt-600)]"
            }`}
          >
            <AnimatedNumber
              value={followupsDueCount > 0 ? followupsDueCount : analytics.user_handling_count}
            />
          </div>
          <div className="text-xs text-[var(--ink-secondary)] mt-1 tabular-nums">
            {followupsDueCount > 0
              ? `${analytics.user_handling_count} manual • ${analytics.draft_ready_count} pending approval`
              : `${analytics.draft_ready_count} drafts awaiting approval`}
          </div>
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
          <div className="relative z-10 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-white font-display">
                Playbook A/B Reply Analytics
              </h2>
              <p className="text-sm text-slate-400">
                Live buyer reply attribution across your active GTM outreach playbooks.
              </p>
            </div>
            <Badge variant="darkLavender">
              <Sparkles className="w-3.5 h-3.5" />
              GTM Attribution
            </Badge>
          </div>
          <div className="relative z-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {playbookBreakdown.map((pb, idx) => (
              <div
                key={pb.slug}
                className="rounded-2xl border border-[var(--obsidian-border)] bg-[var(--obsidian-950)]/80 p-4 flex items-center justify-between gap-3"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-white truncate">{pb.name}</span>
                    {idx === 0 && pb.reply_count > 0 && (
                      <Badge variant="darkSuccess" className="text-[10px]">
                        Top
                      </Badge>
                    )}
                  </div>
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

      <Card className="p-4 sm:p-6 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-[var(--ink-primary)] font-display">
              GTM Pipeline &amp; Outreach CRM
            </h2>
            <p className="text-sm text-[var(--ink-secondary)]">
              Buying signals, verified decision-makers, exact email threads sent, days elapsed, and
              follow-up due status.
            </p>
          </div>
          <form
            onSubmit={handleFilterSubmit}
            className="flex flex-col sm:flex-row sm:flex-wrap gap-2 w-full lg:w-auto"
          >
            <div className="relative flex-1 sm:flex-initial">
              <Search className="w-4 h-4 text-[var(--ink-muted)] absolute left-3 top-3" />
              <Input
                type="text"
                aria-label="Search company or contact"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search company or contact"
                className="pl-9 pr-3 py-2 w-full sm:w-56"
              />
            </div>
            <Select
              aria-label="Filter by status"
              value={statusFilter}
              onChange={(e) => {
                setOnlyDueNow(false);
                setStatusFilter(e.target.value);
                void onFilterChange(e.target.value, search, false);
              }}
              className="w-full sm:w-auto"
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
            <div className="flex gap-2">
              <Button type="submit" variant="obsidian" size="md" className="flex-1 sm:flex-initial">
                Filter
              </Button>
              {(statusFilter || search || onlyDueNow) && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setOnlyDueNow(false);
                    setStatusFilter("");
                    setSearch("");
                    void onFilterChange("", "", false);
                  }}
                >
                  Clear
                </Button>
              )}
            </div>
          </form>
        </div>

        {/* Quick CRM Triage Pills */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            type="button"
            onClick={() => void handleQuickFilter("", false)}
            className={`px-3 py-1.5 rounded-full border font-semibold transition cursor-pointer ${
              !statusFilter && !onlyDueNow
                ? "bg-[var(--obsidian-950)] text-white border-[var(--obsidian-950)]"
                : "bg-[var(--surface-stone)] text-[var(--ink-secondary)] border-[var(--border-subtle)] hover:text-[var(--ink-primary)]"
            }`}
          >
            All ({analytics.total_leads})
          </button>
          <button
            type="button"
            onClick={() => void handleQuickFilter("ACTIVE", true)}
            className={`px-3 py-1.5 rounded-full border font-semibold transition cursor-pointer inline-flex items-center gap-1.5 ${
              onlyDueNow
                ? "bg-[var(--warning-bg)] text-[var(--warning-ink)] border-[var(--warning-ink)]/40"
                : "bg-white text-[var(--ink-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-stone)]"
            }`}
          >
            <Clock className="w-3.5 h-3.5" />
            Follow-Up Due Now ({followupsDueCount})
          </button>
          {analytics.draft_ready_count > 0 && (
            <button
              type="button"
              onClick={() => void handleQuickFilter("DRAFT_READY", false)}
              className={`px-3 py-1.5 rounded-full border font-semibold transition cursor-pointer ${
                statusFilter === "DRAFT_READY" && !onlyDueNow
                  ? "bg-[var(--peach-highlight)] text-[var(--ink-primary)] border-[var(--border-strong)]"
                  : "bg-white text-[var(--ink-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-stone)]"
              }`}
            >
              Needs Approval ({analytics.draft_ready_count})
            </button>
          )}
          <button
            type="button"
            onClick={() => void handleQuickFilter("REPLIED", false)}
            className={`px-3 py-1.5 rounded-full border font-semibold transition cursor-pointer ${
              statusFilter === "REPLIED" && !onlyDueNow
                ? "bg-[var(--success-bg)] text-[var(--success-ink)] border-[var(--success-ink)]/35"
                : "bg-white text-[var(--ink-secondary)] border-[var(--border-subtle)] hover:bg-[var(--surface-stone)]"
            }`}
          >
            Replied ({analytics.replied_count})
          </button>
        </div>

        <div className="overflow-x-auto no-scrollbar">
          <table className="block md:table w-full md:min-w-[720px] md:divide-y md:divide-[var(--border-subtle)] text-sm">
            <thead className="hidden md:table-header-group bg-[var(--surface-stone)] text-left text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
              <tr>
                <th className="px-4 py-3 rounded-l-xl">Account &amp; Signal</th>
                <th className="px-4 py-3">Decision-Maker &amp; Source</th>
                <th className="px-4 py-3">Email Sent &amp; Playbook</th>
                <th className="px-4 py-3">Sent &amp; Status</th>
                <th className="px-4 py-3 rounded-r-xl">Follow-Up Timing</th>
              </tr>
            </thead>
            <tbody className="block md:table-row-group space-y-3 md:space-y-0 md:divide-y md:divide-[var(--border-subtle)]">
              {displayedRows.length === 0 ? (
                <tr className="block md:table-row">
                  <td
                    colSpan={5}
                    className="block md:table-cell px-4 py-8 text-center text-[var(--ink-secondary)]"
                  >
                    {onlyDueNow
                      ? "No follow-ups are due right now. All active sequences are on schedule."
                      : "No outreach leads matched yet. Complete onboarding to receive your first Morning Drop."}
                  </td>
                </tr>
              ) : (
                displayedRows.map((row) => {
                  const statusKey = row.thread_status ?? row.lead_status;
                  const badgeVariant = STATUS_BADGE_VARIANT[statusKey] ?? "neutral";
                  const sentTiming = formatRelativeDays(row.latest_sent_at ?? row.sent_at, nowMs);
                  const followupTiming = getFollowupTiming(row, nowMs);
                  const messageCount = row.sent_emails_count ?? (row.sent_at ? 1 : 0);

                  return (
                    <tr
                      key={row.lead_id}
                      className="block md:table-row rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-input)]/75 md:bg-transparent p-4 md:p-0 md:border-0 md:rounded-none hover:bg-[var(--surface-input)] transition"
                    >
                      <td className="block md:table-cell px-0 pb-2 md:px-4 md:py-3.5 align-top">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {row.thread_id ? (
                            <button
                              type="button"
                              onClick={() => void handleOpenRow(row)}
                              className="font-semibold text-[var(--ink-primary)] hover:text-[var(--cobalt-600)] hover:underline text-left cursor-pointer"
                            >
                              {row.company_name}
                            </button>
                          ) : (
                            <span className="font-semibold text-[var(--ink-primary)]">
                              {row.company_name}
                            </span>
                          )}
                          {row.match_score > 0 && (
                            <Badge variant="paper" className="text-[10px] tabular-nums">
                              {Math.round(row.match_score * 100)}% fit
                            </Badge>
                          )}
                        </div>
                        <div className="text-xs text-[var(--ink-secondary)] break-all sm:break-normal">
                          {row.domain}
                        </div>
                        {(row.signal_source || row.funding_summary) && (
                          <div className="mt-1 flex flex-wrap items-center gap-1">
                            {row.signal_source &&
                              (row.signal_url && /^https?:\/\//i.test(row.signal_url) ? (
                                <a
                                  href={row.signal_url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex items-center gap-1 rounded-full bg-[var(--info-bg)] px-2 py-0.5 text-[10px] font-semibold text-[var(--info-ink)] hover:underline"
                                >
                                  {row.signal_source}
                                  <ExternalLink className="w-2.5 h-2.5" />
                                </a>
                              ) : (
                                <Badge variant="info" className="text-[10px]">
                                  {row.signal_source}
                                </Badge>
                              ))}
                            {row.funding_summary && (
                              <Badge variant="neutral" className="text-[10px] max-w-[180px] truncate">
                                {row.funding_summary}
                              </Badge>
                            )}
                          </div>
                        )}
                      </td>

                      <td className="block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top border-t border-[var(--border-subtle)]/60 md:border-t-0">
                        <div className="text-[var(--ink-primary)] font-medium">
                          {row.contact_name ?? "Pending lookup"}
                          {row.contact_role ? (
                            <span className="text-xs font-normal text-[var(--ink-secondary)]">
                              {" "}
                              • {row.contact_role}
                            </span>
                          ) : null}
                        </div>
                        <div className="text-xs text-[var(--ink-secondary)] break-all sm:break-normal">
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

                      <td className="block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 md:max-w-xs text-[var(--ink-primary)] align-top border-t border-[var(--border-subtle)]/60 md:border-t-0">
                        <div className="break-words md:truncate font-medium">
                          {row.subject ?? "Awaiting your approval"}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          {row.email_type_slug && (
                            <Badge variant="neutral" className="rounded truncate max-w-[180px]">
                              {formatPlaybookTitle(row.email_type_slug)}
                            </Badge>
                          )}
                          {row.thread_id ? (
                            <button
                              type="button"
                              onClick={() => void handleOpenRow(row)}
                              className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--cobalt-600)] hover:underline cursor-pointer"
                            >
                              <Mail className="w-3 h-3" />
                              {messageCount > 1 ? `View thread (${messageCount})` : "View email"}
                            </button>
                          ) : (
                            <button
                              type="button"
                              onClick={() => void handleOpenRow(row)}
                              className="inline-flex items-center gap-1 text-xs font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] hover:underline cursor-pointer"
                            >
                              Match details
                            </button>
                          )}
                        </div>
                      </td>

                      <td className="block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top border-t border-[var(--border-subtle)]/60 md:border-t-0">
                        <div className="flex flex-wrap items-center justify-between gap-2 md:block">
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
                          {sentTiming ? (
                            <div className="md:mt-1.5 text-xs text-[var(--ink-secondary)] tabular-nums text-right md:text-left">
                              <div className="font-medium text-[var(--ink-primary)]">
                                {sentTiming.relative}
                              </div>
                              <div className="text-[11px] text-[var(--ink-muted)]">
                                {sentTiming.exactDate}
                              </div>
                            </div>
                          ) : (
                            <div className="md:mt-1.5 text-xs text-[var(--ink-muted)]">
                              Not sent yet
                            </div>
                          )}
                        </div>
                      </td>

                      <td className="block md:table-cell px-0 pt-2 md:px-4 md:py-3.5 align-top tabular-nums border-t border-[var(--border-subtle)]/60 md:border-t-0">
                        <div className="flex flex-wrap items-center justify-between gap-2 md:block">
                          <div className="text-xs font-semibold text-[var(--ink-primary)]">
                            Step {row.followup_step}/3
                          </div>
                          <Badge variant={followupTiming.variant} className="md:mt-1">
                            {followupTiming.label}
                          </Badge>
                        </div>
                        {followupTiming.detail && (
                          <div className="text-[11px] text-[var(--ink-muted)] mt-1">
                            {followupTiming.detail}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Click-Through CRM Thread & Sent Email Viewer */}
      {selectedLead && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-end bg-black/50 backdrop-blur-xs"
          onClick={closeModal}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="crm-thread-dialog-title"
            className="h-[100dvh] w-full max-w-2xl bg-white shadow-2xl border-l border-[var(--border-subtle)] flex flex-col overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="px-4 sm:px-6 py-4 sm:py-5 border-b border-[var(--border-subtle)] bg-[var(--surface-stone)] flex items-start justify-between gap-4">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h3
                    id="crm-thread-dialog-title"
                    className="text-lg sm:text-xl font-semibold text-[var(--ink-primary)] font-display truncate"
                  >
                    {selectedLead.company_name}
                  </h3>
                  <Badge
                    variant={
                      STATUS_BADGE_VARIANT[
                        threadDetail?.status ?? selectedLead.thread_status ?? selectedLead.lead_status
                      ] ?? "neutral"
                    }
                  >
                    {STATUS_LABELS[
                      threadDetail?.status ?? selectedLead.thread_status ?? selectedLead.lead_status
                    ] ?? selectedLead.lead_status}
                  </Badge>
                  {(threadDetail?.signal_source ?? selectedLead.signal_source) && (
                    <Badge variant="info">
                      {threadDetail?.signal_source ?? selectedLead.signal_source}
                    </Badge>
                  )}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-[var(--ink-secondary)]">
                  <span>{selectedLead.domain}</span>
                  <span>•</span>
                  <span>
                    {selectedLead.contact_name ?? "Contact pending"}
                    {selectedLead.contact_role ? ` (${selectedLead.contact_role})` : ""}
                  </span>
                  {selectedLead.contact_email && (
                    <>
                      <span>•</span>
                      <span className="font-mono break-all">{selectedLead.contact_email}</span>
                    </>
                  )}
                </div>
              </div>
              <button
                type="button"
                aria-label="Close thread details"
                onClick={closeModal}
                className="p-2 rounded-xl border border-[var(--border-subtle)] bg-white text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] transition cursor-pointer shrink-0"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Modal Body */}
            <div className="flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6 pb-[max(1.5rem,env(safe-area-inset-bottom))] space-y-5">
              {/* Match & Verified Source Summary */}
              <Card variant="stone" className="p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
                    Match Rationale &amp; Verified Contact Source
                  </span>
                  {selectedLead.match_score > 0 && (
                    <Badge variant="paper" className="tabular-nums">
                      {Math.round(selectedLead.match_score * 100)}% fit
                    </Badge>
                  )}
                </div>
                {selectedLead.match_reason && (
                  <p className="text-sm text-[var(--ink-primary)] leading-relaxed">
                    {selectedLead.match_reason}
                  </p>
                )}
                {(threadDetail?.funding_summary ?? selectedLead.funding_summary) && (
                  <p className="text-xs text-[var(--ink-secondary)]">
                    Company note: {threadDetail?.funding_summary ?? selectedLead.funding_summary}
                  </p>
                )}
                <div className="flex flex-wrap items-center gap-4 pt-1 text-xs">
                  {selectedLead.email_source && /^https?:\/\//i.test(selectedLead.email_source) && (
                    <a
                      href={selectedLead.email_source}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-[var(--cobalt-600)] hover:underline"
                    >
                      Verified contact source <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                  {(threadDetail?.signal_url ?? selectedLead.signal_url) &&
                    /^https?:\/\//i.test(
                      (threadDetail?.signal_url ?? selectedLead.signal_url) || ""
                    ) && (
                      <a
                        href={(threadDetail?.signal_url ?? selectedLead.signal_url) || "#"}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 font-medium text-[var(--cobalt-600)] hover:underline"
                      >
                        Signal link <ExternalLink className="w-3 h-3" />
                      </a>
                    )}
                </div>
              </Card>

              {threadError && (
                <Alert variant="danger" role="alert">
                  <span>{threadError}</span>
                  {selectedLead.thread_id && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void handleOpenRow(selectedLead)}
                    >
                      Retry
                    </Button>
                  )}
                </Alert>
              )}

              {threadLoading ? (
                <div className="py-10 text-center text-sm text-[var(--ink-secondary)]">
                  Loading sent email thread...
                </div>
              ) : !selectedLead.thread_id ? (
                <Card className="p-5 space-y-2">
                  <div className="text-sm font-semibold text-[var(--ink-primary)]">
                    No email sent yet
                  </div>
                  <p className="text-sm text-[var(--ink-secondary)]">
                    {selectedLead.lead_status === "DRAFT_READY"
                      ? "This draft is waiting for your 1-tap approval in your daily copilot chat."
                      : "Verified contact lookup is still running for this lead (7-day retry window)."}
                  </p>
                </Card>
              ) : threadDetail ? (
                <div className="space-y-4">
                  {(() => {
                    const modalFollowupTiming = getFollowupTiming(
                      {
                        ...selectedLead,
                        thread_status: threadDetail.status,
                        followup_step: threadDetail.followup_step,
                        next_followup_at: threadDetail.next_followup_at ?? null,
                        ooo_return_date: threadDetail.ooo_return_date ?? null,
                      },
                      nowMs
                    );
                    return (
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <h4 className="text-sm font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
                          Sent Email History ({threadDetail.sent_emails.length})
                        </h4>
                        <div className="flex items-center gap-2">
                          <Badge variant={modalFollowupTiming.variant}>
                            {modalFollowupTiming.label}
                          </Badge>
                          {(threadDetail.status === "ACTIVE" ||
                            threadDetail.status === "OOO_PAUSED") && (
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={completingThread}
                              onClick={() => void handleMarkComplete()}
                            >
                              <CheckCircle2 className="w-3.5 h-3.5" />
                              {completingThread ? "Stopping..." : "Mark Sequence Complete"}
                            </Button>
                          )}
                        </div>
                      </div>
                    );
                  })()}

                  {threadDetail.sent_emails.length === 0 ? (
                    <Card className="p-5 text-sm text-[var(--ink-secondary)]">
                      No dispatched messages recorded on this thread yet.
                    </Card>
                  ) : (
                    threadDetail.sent_emails.map((emailItem) => {
                      const timing = formatRelativeDays(emailItem.sent_at, nowMs);
                      const exactTs = new Date(emailItem.sent_at).toLocaleString();
                      return (
                        <Card key={emailItem.id} className="p-5 space-y-3">
                          <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-[var(--border-subtle)]">
                            <div>
                              <div className="flex flex-wrap items-center gap-2">
                                <Badge variant="obsidian">{stepLabel(emailItem.sequence_step)}</Badge>
                                {emailItem.email_type_slug && (
                                  <Badge variant="neutral">
                                    {formatPlaybookTitle(emailItem.email_type_slug)}
                                  </Badge>
                                )}
                                {emailItem.has_resume_attachment && (
                                  <Badge variant="info">
                                    <Paperclip className="w-3 h-3" />
                                    Product Deck PDF attached
                                  </Badge>
                                )}
                              </div>
                              <div className="mt-2 text-sm font-semibold text-[var(--ink-primary)]">
                                {emailItem.subject}
                              </div>
                              <div className="text-xs text-[var(--ink-secondary)] mt-0.5">
                                To: {emailItem.recipient_email} •{" "}
                                {timing ? `${timing.relative} (${exactTs})` : exactTs}
                              </div>
                            </div>
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              onClick={() => {
                                if (navigator.clipboard?.writeText) {
                                  void navigator.clipboard
                                    .writeText(`Subject: ${emailItem.subject}\n\n${emailItem.plain_body}`)
                                    .catch(() => undefined);
                                }
                                setCopiedEmailId(emailItem.id);
                                if (copyTimerRef.current !== null) {
                                  window.clearTimeout(copyTimerRef.current);
                                }
                                copyTimerRef.current = window.setTimeout(() => {
                                  setCopiedEmailId((prev) => (prev === emailItem.id ? null : prev));
                                  copyTimerRef.current = null;
                                }, 2000);
                              }}
                            >
                              {copiedEmailId === emailItem.id ? (
                                <>
                                  <Check className="w-3.5 h-3.5 text-[var(--success-ink)]" />
                                  Copied
                                </>
                              ) : (
                                <>
                                  <Copy className="w-3.5 h-3.5" />
                                  Copy email
                                </>
                              )}
                            </Button>
                          </div>

                          <div className="rounded-xl bg-[var(--surface-input)] border border-[var(--border-subtle)] p-4 text-sm text-[var(--ink-primary)] whitespace-pre-wrap leading-relaxed">
                            {emailItem.plain_body}
                          </div>

                          {emailItem.proof_points_used.length > 0 && (
                            <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--ink-secondary)]">
                              <FileText className="w-3.5 h-3.5 text-[var(--cobalt-600)]" />
                              <span>Proof points referenced:</span>
                              {emailItem.proof_points_used.map((pp) => (
                                <Badge key={pp} variant="paper" className="font-mono text-[10px]">
                                  {pp}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </Card>
                      );
                    })
                  )}
                </div>
              ) : null}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
