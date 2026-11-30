"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, LogOut, ShieldCheck, Sparkles, X } from "lucide-react";
import { ApiError, apiClient } from "@/lib/api";
import { formatChannelName, formatPlanName, formatPlaybookTitle } from "@/lib/labels";
import type {
  BillingSummaryResponse,
  ChannelOptionStatus,
  ChannelType,
  DashboardOverview,
  EmailTypeConfig,
  LedgerResponse,
  ProofCard,
  VerifyAuthResponse,
} from "@/lib/types";
import { BillingPanel } from "./BillingPanel";
import { ChannelSelector } from "./ChannelSelector";
import { GrowthPanel } from "./GrowthPanel";
import { LandingPage } from "./LandingPage";
import { LedgerAnalytics } from "./LedgerAnalytics";
import { OnboardingView } from "./OnboardingView";
import { PlaybookEditor } from "./PlaybookEditor";
import { Alert } from "./ui/alert";
import { AnimatedNumber } from "./ui/animated-number";
import { Badge } from "./ui/badge";
import { BorderTrail } from "./ui/border-trail";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { ContinuousTabs } from "./ui/continuous-tabs";
import { Spotlight } from "./ui/spotlight";
import { StatusIndicator } from "./ui/status-indicator";

type TabKey = "onboarding" | "playbooks" | "ledger" | "channels" | "growth" | "billing";

const TOKEN_STORAGE_KEY = "outreach_copilot_token";
const REFERRAL_STORAGE_KEY = "outreach_copilot_referral";

export function TrustDashboard() {
  const [token, setToken] = useState<string | null>(null);
  const [referralCode, setReferralCode] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const [activeTab, setActiveTab] = useState<TabKey>("onboarding");

  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [proofCards, setProofCards] = useState<ProofCard[]>([]);
  const [playbooksState, setPlaybooksState] = useState<{
    active_slug: string;
    playbooks: EmailTypeConfig[];
  } | null>(null);
  const [ledger, setLedger] = useState<LedgerResponse | null>(null);
  const [channelsState, setChannelsState] = useState<{
    preferred_channel: ChannelType;
    channels: ChannelOptionStatus[];
  } | null>(null);
  const [billing, setBilling] = useState<BillingSummaryResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [bannerNotice, setBannerNotice] = useState<{
    tone: "success" | "warning";
    text: string;
  } | null>(null);
  const [ledgerTriagePreset, setLedgerTriagePreset] = useState<{
    key: number;
    statusFilter: string;
    dueNow: boolean;
  } | null>(null);

  const loadAll = useCallback(async (authToken: string) => {
    setLoadError(null);
    try {
      const [ov, cards, pb, led, ch, bill] = await Promise.all([
        apiClient.getOverview(authToken),
        apiClient.listProofCards(authToken),
        apiClient.listPlaybooks(authToken),
        apiClient.getLedger(authToken),
        apiClient.getChannels(authToken),
        apiClient.getBilling(authToken),
      ]);
      setOverview(ov);
      setProofCards(cards.proof_cards);
      setPlaybooksState(pb);
      setLedger(led);
      setChannelsState(ch);
      setBilling(bill);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setLoadError("Session expired. Please sign in again.");
        window.localStorage.removeItem(TOKEN_STORAGE_KEY);
        setToken(null);
      } else {
        setLoadError(
          err instanceof ApiError ? err.message : "Service temporarily unreachable. Please retry."
        );
      }
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const billingParam = params.get("billing");
    const gmailParam = params.get("gmail");
    const slackParam = params.get("slack");
    const refParam = params.get("ref");
    if (refParam && refParam.trim()) {
      const cleanedRef = refParam.trim().toUpperCase();
      window.localStorage.setItem(REFERRAL_STORAGE_KEY, cleanedRef);
      setReferralCode(cleanedRef);
    } else {
      const savedRef = window.localStorage.getItem(REFERRAL_STORAGE_KEY);
      if (savedRef) setReferralCode(savedRef);
    }
    if (billingParam === "success") {
      setBannerNotice({
        tone: "success",
        text: "Subscription updated! Your new plan limits are now active.",
      });
    } else if (billingParam === "cancelled") {
      setBannerNotice({
        tone: "warning",
        text: "Checkout was cancelled. Your current plan remains unchanged.",
      });
    } else if (gmailParam === "connected") {
      setBannerNotice({
        tone: "success",
        text: "Gmail connected safely. Warm-up guardrails are active.",
      });
    } else if (gmailParam === "cancelled") {
      setBannerNotice({
        tone: "warning",
        text: "Gmail connection was cancelled. You can connect anytime in Setup.",
      });
    } else if (gmailParam === "error") {
      setBannerNotice({
        tone: "warning",
        text: "Gmail authorization expired or could not be completed. Please try connecting again.",
      });
    } else if (slackParam === "installed") {
      setBannerNotice({
        tone: "success",
        text: "Slack Copilot connected to your workspace.",
      });
    } else if (slackParam === "cancelled") {
      setBannerNotice({
        tone: "warning",
        text: "Slack connection was cancelled.",
      });
    } else if (slackParam === "error") {
      setBannerNotice({
        tone: "warning",
        text: "Slack connection expired or could not be completed. Please try again.",
      });
    }
    if (billingParam || gmailParam || slackParam || refParam) {
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, []);

  useEffect(() => {
    const saved = window.localStorage.getItem(TOKEN_STORAGE_KEY);
    if (saved) {
      setToken(saved);
      void loadAll(saved).finally(() => setHydrated(true));
    } else {
      setHydrated(true);
    }
  }, [loadAll]);

  async function handleAuthenticated(auth: VerifyAuthResponse) {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, auth.access_token);
    window.localStorage.removeItem(REFERRAL_STORAGE_KEY);
    setReferralCode(null);
    setToken(auth.access_token);
    await loadAll(auth.access_token);
  }

  async function handleLogout() {
    await apiClient.logout(token).catch(() => undefined);
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    setToken(null);
    setOverview(null);
    setProofCards([]);
    setPlaybooksState(null);
    setLedger(null);
    setChannelsState(null);
    setBilling(null);
    setLoadError(null);
    setLedgerTriagePreset(null);
    setActiveTab("onboarding");
  }

  async function handleLedgerFilter(statusFilter: string, search: string, dueNow = false) {
    if (!token) return;
    setLoadError(null);
    try {
      const led = await apiClient.getLedger(token, statusFilter, search, dueNow);
      setLedger(led);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setLoadError("Session expired. Please sign in again.");
        window.localStorage.removeItem(TOKEN_STORAGE_KEY);
        setToken(null);
        setOverview(null);
      } else {
        setLoadError(
          err instanceof ApiError ? err.message : "Could not filter ledger. Please retry."
        );
      }
    }
  }

  function handleJumpToNeedsYou() {
    const dueCount = ledger?.analytics.followups_due_count ?? 0;
    const draftCount = ledger?.analytics.draft_ready_count ?? 0;
    const preset =
      dueCount > 0
        ? { key: Date.now(), statusFilter: "ACTIVE", dueNow: true }
        : draftCount > 0
          ? { key: Date.now(), statusFilter: "DRAFT_READY", dueNow: false }
          : { key: Date.now(), statusFilter: "", dueNow: false };
    setLedgerTriagePreset(preset);
    setActiveTab("ledger");
    if (preset.statusFilter || preset.dueNow) {
      void handleLedgerFilter(preset.statusFilter, "", preset.dueNow);
    }
  }

  if (!hydrated) {
    return (
      <div className="min-h-screen bg-[var(--surface-stone)] flex items-center justify-center text-sm text-[var(--ink-secondary)]">
        Loading workspace...
      </div>
    );
  }

  if (!token || !overview) {
    return (
      <LandingPage
        onAuthenticated={handleAuthenticated}
        loadError={loadError}
        onRetrySession={token ? () => void loadAll(token) : undefined}
        onClearSession={token ? () => void handleLogout() : undefined}
        referralCode={referralCode}
      />
    );
  }

  const tabs: { id: TabKey; label: string }[] = [
    { id: "onboarding", label: "Onboarding & Setup" },
    { id: "playbooks", label: "Playbooks" },
    { id: "ledger", label: "Ledger & Analytics" },
    { id: "channels", label: "Daily Copilot Channel" },
    { id: "growth", label: "Digest & Growth" },
    { id: "billing", label: "Plan & Billing" },
  ];

  const isMarketing = overview.workspace.mode === "PRODUCT_MARKETING";
  const usedToday = overview.warmup.sent_today + overview.warmup.queued_today;
  const limitToday = overview.warmup.effective_daily_limit;
  const activePlaybookName =
    playbooksState?.playbooks.find((p) => p.slug === overview.profile.active_email_type_slug)
      ?.name ?? formatPlaybookTitle(overview.profile.active_email_type_slug);
  const needsAttentionCount =
    (ledger?.analytics.draft_ready_count ?? 0) + (ledger?.analytics.followups_due_count ?? 0);

  return (
    <div className="min-h-screen bg-[var(--surface-stone)] text-[var(--ink-primary)]">
      <header
        className={`sticky top-0 z-30 backdrop-blur-md border-b transition-colors ${
          isMarketing
            ? "bg-[var(--obsidian-950)]/95 text-white border-[var(--obsidian-border)]"
            : "bg-white/92 text-[var(--ink-primary)] border-[var(--border-subtle)]"
        }`}
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`h-7 w-7 rounded-lg inline-flex items-center justify-center ${
                  isMarketing
                    ? "bg-[var(--obsidian-850)] border border-[var(--obsidian-border)] text-white"
                    : "bg-[var(--obsidian-950)] text-white"
                }`}
              >
                <ShieldCheck className="w-4 h-4 text-[var(--cobalt-tint)]" />
              </span>
              <span
                className={`text-lg font-bold tracking-tight ${
                  isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                }`}
              >
                Outreach Copilot
              </span>
              <Badge variant={isMarketing ? "darkLavender" : "success"} className="text-xs">
                {isMarketing ? "Product Marketing • GTM" : "Job Hunt • Direct"}
              </Badge>
              <Badge
                variant={
                  overview.user.plan_tier === "FREE"
                    ? isMarketing
                      ? "darkPeach"
                      : "neutral"
                    : "obsidian"
                }
                className="text-xs"
              >
                {formatPlanName(overview.user.plan_tier)}
              </Badge>
            </div>
            <div
              className={`text-xs mt-1 tabular-nums ${
                isMarketing ? "text-slate-400" : "text-[var(--ink-secondary)]"
              }`}
            >
              {overview.user.email} • Daily quota: {usedToday}/{limitToday} • Warm-up Day{" "}
              {overview.warmup.warmup_day}
            </div>
          </div>

          <Button
            type="button"
            variant={isMarketing ? "outlineDark" : "outline"}
            size="sm"
            onClick={handleLogout}
            className="self-start sm:self-auto px-3.5 py-2"
          >
            <LogOut className="w-3.5 h-3.5" />
            Sign Out
          </Button>
        </div>

        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <ContinuousTabs
            variant="underline"
            tone={isMarketing ? "obsidian" : "light"}
            ariaLabel="Dashboard sections"
            value={activeTab}
            onValueChange={setActiveTab}
            items={tabs}
          />
        </div>
      </header>

      <main className="max-w-6xl mx-auto px-4 sm:px-6 py-7 space-y-6">
        {/* Obsidian Live Workspace Telemetry Strip */}
        <Card
          variant="obsidianElevated"
          className="relative overflow-hidden px-5 py-4 flex flex-col md:flex-row md:items-center md:justify-between gap-4"
        >
          <Spotlight size={240} />
          <BorderTrail size={68} />
          <div className="relative z-10 flex items-center gap-3">
            <span className="h-9 w-9 rounded-xl bg-[var(--obsidian-850)] border border-[var(--obsidian-border)] inline-flex items-center justify-center shrink-0">
              <Sparkles className="w-4 h-4 text-[var(--cobalt-tint)]" />
            </span>
            <div>
              <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-wider text-[var(--cobalt-tint)]">
                <StatusIndicator state="active" size="sm" />
                <span>
                  {isMarketing
                    ? "GTM Signal Command • Guardrails Active"
                    : "Candidate Copilot • Guardrails Active"}
                </span>
              </div>
              <div className="text-sm font-medium text-white">
                {overview.gmail.connected
                  ? `Sending via ${overview.gmail.account_email}`
                  : "Connect Gmail to activate warm-up dispatch"}{" "}
                • Copilot:{" "}
                <span className="text-[var(--gold-accent)]">
                  {formatChannelName(overview.preferred_channel)}
                </span>
              </div>
            </div>
          </div>

          <div className="relative z-10 flex flex-wrap items-center gap-3 text-xs tabular-nums">
            <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] px-3 py-1.5">
              <span className="text-slate-400">Active playbook: </span>
              <span className="font-semibold text-[var(--cobalt-tint)]">{activePlaybookName}</span>
            </div>
            <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] px-3 py-1.5">
              <span className="text-slate-400">Proofs: </span>
              <span className="font-semibold text-white">
                <AnimatedNumber value={proofCards.length} />
              </span>
            </div>
            {needsAttentionCount > 0 && (
              <button
                type="button"
                onClick={handleJumpToNeedsYou}
                className="rounded-xl bg-[var(--gold-accent)]/15 border border-[var(--gold-accent)]/35 px-3 py-1.5 font-semibold text-[var(--gold-accent)] hover:bg-[var(--gold-accent)]/25 transition cursor-pointer"
              >
                Needs you: {needsAttentionCount}
              </button>
            )}
            <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] px-3 py-1.5">
              <span className="text-slate-400">Remaining today: </span>
              <span className="font-semibold text-[var(--gold-accent)]">
                <AnimatedNumber value={overview.warmup.remaining_today} />
              </span>
            </div>
          </div>
        </Card>

        {bannerNotice && (
          <Alert variant={bannerNotice.tone}>
            <span className="inline-flex items-center gap-2">
              {bannerNotice.tone === "warning" ? (
                <AlertTriangle className="w-4 h-4 shrink-0" />
              ) : (
                <CheckCircle2 className="w-4 h-4 shrink-0" />
              )}
              {bannerNotice.text}
            </span>
            <button
              type="button"
              onClick={() => setBannerNotice(null)}
              aria-label="Dismiss notification"
              className="p-1 rounded-lg hover:bg-black/5 transition cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </Alert>
        )}

        {loadError && (
          <Alert variant="warning" role="alert">
            <span>{loadError}</span>
          </Alert>
        )}

        {activeTab === "onboarding" && (
          <OnboardingView
            token={token}
            overview={overview}
            proofCards={proofCards}
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "playbooks" && playbooksState && (
          <PlaybookEditor
            token={token}
            activeSlug={playbooksState.active_slug}
            playbooks={playbooksState.playbooks}
            workspaceMode={overview.workspace.mode}
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "ledger" && ledger && (
          <LedgerAnalytics
            ledger={ledger}
            token={token}
            workspaceMode={overview.workspace.mode}
            onFilterChange={handleLedgerFilter}
            onRefresh={() => loadAll(token)}
            triagePreset={ledgerTriagePreset}
          />
        )}
        {activeTab === "channels" && channelsState && (
          <ChannelSelector
            token={token}
            preferredChannel={channelsState.preferred_channel}
            channels={channelsState.channels}
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "growth" && (
          <GrowthPanel
            token={token}
            workspaceMode={overview.workspace.mode}
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "billing" && billing && (
          <BillingPanel
            token={token}
            billing={billing}
            workspaceMode={overview.workspace.mode}
          />
        )}
      </main>
    </div>
  );
}
