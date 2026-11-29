"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, LogOut, ShieldCheck, Sparkles, X } from "lucide-react";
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
import { LandingPage } from "./LandingPage";
import { LedgerAnalytics } from "./LedgerAnalytics";
import { OnboardingView } from "./OnboardingView";
import { PlaybookEditor } from "./PlaybookEditor";

type TabKey = "onboarding" | "playbooks" | "ledger" | "channels" | "billing";

const TOKEN_STORAGE_KEY = "outreach_copilot_token";

export function TrustDashboard() {
  const [token, setToken] = useState<string | null>(null);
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
  const [bannerNotice, setBannerNotice] = useState<string | null>(null);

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
          err instanceof ApiError ? err.message : "API temporarily unreachable. Please retry."
        );
      }
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const billingParam = params.get("billing");
    const gmailParam = params.get("gmail");
    const slackParam = params.get("slack");
    if (billingParam === "success") {
      setBannerNotice("Subscription updated! Your new plan limits are now active.");
    } else if (billingParam === "cancelled") {
      setBannerNotice("Checkout was cancelled. Your current plan remains unchanged.");
    } else if (gmailParam === "connected") {
      setBannerNotice("Gmail connected safely. Warm-up guardrails are active.");
    } else if (gmailParam === "cancelled") {
      setBannerNotice("Gmail connection was cancelled. You can connect anytime in Setup.");
    } else if (slackParam === "installed") {
      setBannerNotice("Slack Copilot connected to your workspace.");
    } else if (slackParam === "cancelled") {
      setBannerNotice("Slack connection was cancelled.");
    }
    if (billingParam || gmailParam || slackParam) {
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
    setActiveTab("onboarding");
  }

  async function handleLedgerFilter(statusFilter: string, search: string) {
    if (!token) return;
    setLoadError(null);
    try {
      const led = await apiClient.getLedger(token, statusFilter, search);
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

  if (!hydrated) {
    return (
      <div className="min-h-screen bg-[#f5f4f1] flex items-center justify-center text-sm text-[#5c5c66]">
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
      />
    );
  }

  const tabs: { key: TabKey; label: string }[] = [
    { key: "onboarding", label: "Onboarding & Setup" },
    { key: "playbooks", label: "Playbooks" },
    { key: "ledger", label: "Ledger & Analytics" },
    { key: "channels", label: "Daily Copilot Channel" },
    { key: "billing", label: "Plan & Billing" },
  ];

  const usedToday = overview.warmup.sent_today + overview.warmup.queued_today;
  const limitToday = overview.warmup.effective_daily_limit;
  const activePlaybookName =
    playbooksState?.playbooks.find((p) => p.slug === overview.profile.active_email_type_slug)
      ?.name ?? formatPlaybookTitle(overview.profile.active_email_type_slug);

  return (
    <div className="min-h-screen bg-[#f5f4f1] text-[#0b0b0c]">
      <header className="sticky top-0 z-30 bg-white/95 backdrop-blur-md border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="h-7 w-7 rounded-lg bg-[#080a0f] text-white inline-flex items-center justify-center">
                <ShieldCheck className="w-4 h-4 text-[#b8c5ff]" />
              </span>
              <span className="text-lg font-bold tracking-tight text-[#0b0b0c]">
                Outreach Copilot
              </span>
              <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-[#e6f4ea] border border-[#137333]/15 text-[#137333] text-xs font-semibold">
                {overview.workspace.mode === "JOB_HUNT" ? "Job Hunt" : "Product Marketing"}
              </span>
              <span
                className={`px-2.5 py-0.5 rounded-full text-xs font-semibold ${
                  overview.user.plan_tier === "FREE"
                    ? "bg-[#f5f4f1] text-[#5c5c66] border border-[#ececec]"
                    : "bg-[#080a0f] text-[#f5c46b] border border-[#344054]"
                }`}
              >
                {formatPlanName(overview.user.plan_tier)}
              </span>
            </div>
            <div className="text-xs text-[#5c5c66] mt-1 tabular-nums">
              {overview.user.email} • Daily quota: {usedToday}/{limitToday} • Warm-up Day{" "}
              {overview.warmup.warmup_day}
            </div>
          </div>

          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#dcdad4] bg-white px-3.5 py-2 text-xs font-semibold text-[#0b0b0c] hover:bg-[#f5f4f1] self-start sm:self-auto transition cursor-pointer"
          >
            <LogOut className="w-3.5 h-3.5" />
            Sign Out
          </button>
        </div>

        <nav
          className="max-w-6xl mx-auto px-4 sm:px-6 flex gap-1 overflow-x-auto"
          aria-label="Dashboard sections"
        >
          {tabs.map((tab) => (
            <button
              key={tab.key}
              type="button"
              aria-current={activeTab === tab.key ? "page" : undefined}
              onClick={() => setActiveTab(tab.key)}
              className={`px-4 py-2.5 text-sm font-semibold border-b-2 whitespace-nowrap transition cursor-pointer ${
                activeTab === tab.key
                  ? "border-[#3064f2] text-[#0b0b0c]"
                  : "border-transparent text-[#5c5c66] hover:text-[#0b0b0c]"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </nav>
      </header>

      <main className="max-w-6xl mx-auto px-4 sm:px-6 py-7 space-y-6">
        {/* Obsidian Live Workspace Telemetry Strip */}
        <section className="obsidian-card text-white px-5 py-4 flex flex-col md:flex-row md:items-center md:justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="h-9 w-9 rounded-xl bg-[#192232] border border-[#344054] inline-flex items-center justify-center shrink-0">
              <Sparkles className="w-4 h-4 text-[#b8c5ff]" />
            </span>
            <div>
              <div className="text-xs font-mono uppercase tracking-wider text-[#b8c5ff]">
                Workspace Status • Guardrails Active
              </div>
              <div className="text-sm font-medium text-white">
                {overview.gmail.connected
                  ? `Sending via ${overview.gmail.account_email}`
                  : "Connect Gmail to activate warm-up dispatch"}{" "}
                • Copilot:{" "}
                <span className="text-[#f5c46b]">{formatChannelName(overview.preferred_channel)}</span>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs tabular-nums">
            <div className="rounded-xl bg-[#080a0f] border border-[#344054] px-3 py-1.5">
              <span className="text-slate-400">Active playbook: </span>
              <span className="font-semibold text-[#b8c5ff]">{activePlaybookName}</span>
            </div>
            <div className="rounded-xl bg-[#080a0f] border border-[#344054] px-3 py-1.5">
              <span className="text-slate-400">Proofs: </span>
              <span className="font-semibold text-white">{proofCards.length}</span>
            </div>
            <div className="rounded-xl bg-[#080a0f] border border-[#344054] px-3 py-1.5">
              <span className="text-slate-400">Remaining today: </span>
              <span className="font-semibold text-[#f5c46b]">
                {overview.warmup.remaining_today}
              </span>
            </div>
          </div>
        </section>

        {bannerNotice && (
          <div className="rounded-2xl bg-[#e6f4ea] border border-[#137333]/20 px-4 py-3 text-sm font-medium text-[#137333] flex items-center justify-between gap-3">
            <span className="inline-flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 shrink-0" />
              {bannerNotice}
            </span>
            <button
              type="button"
              onClick={() => setBannerNotice(null)}
              aria-label="Dismiss notification"
              className="p-1 rounded-lg hover:bg-[#137333]/10 transition cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {loadError && (
          <div
            role="alert"
            className="rounded-2xl bg-[#feefc3] border border-[#8a5300]/20 px-4 py-3 text-sm text-[#8a5300]"
          >
            {loadError}
          </div>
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
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "ledger" && ledger && (
          <LedgerAnalytics ledger={ledger} onFilterChange={handleLedgerFilter} />
        )}
        {activeTab === "channels" && channelsState && (
          <ChannelSelector
            token={token}
            preferredChannel={channelsState.preferred_channel}
            channels={channelsState.channels}
            onRefresh={() => loadAll(token)}
          />
        )}
        {activeTab === "billing" && billing && (
          <BillingPanel token={token} billing={billing} />
        )}
      </main>
    </div>
  );
}
