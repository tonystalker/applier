"use client";

import { useCallback, useEffect, useState } from "react";
import { LogOut, ShieldCheck } from "lucide-react";
import { ApiError, apiClient } from "@/lib/api";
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
import { AuthGate } from "./AuthGate";
import { BillingPanel } from "./BillingPanel";
import { ChannelSelector } from "./ChannelSelector";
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
  }

  async function handleLedgerFilter(statusFilter: string, search: string) {
    if (!token) return;
    const led = await apiClient.getLedger(token, statusFilter, search);
    setLedger(led);
  }

  if (!hydrated) {
    return (
      <div className="min-h-screen flex items-center justify-center text-sm text-slate-500">
        Loading workspace...
      </div>
    );
  }

  if (!token || !overview) {
    return (
      <div>
        {loadError && (
          <div className="bg-amber-50 border-b border-amber-200 px-4 py-2 text-center text-xs text-amber-900">
            {loadError}
          </div>
        )}
        <AuthGate onAuthenticated={handleAuthenticated} />
      </div>
    );
  }

  const tabs: { key: TabKey; label: string }[] = [
    { key: "onboarding", label: "Onboarding & Setup" },
    { key: "playbooks", label: "Playbooks" },
    { key: "ledger", label: "Ledger & Analytics" },
    { key: "channels", label: "Daily Copilot Channel" },
    { key: "billing", label: "Plan & Billing" },
  ];

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="bg-white border-b border-slate-200">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 py-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-lg font-bold text-slate-900">Outreach Copilot</span>
              <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 text-xs font-semibold">
                <ShieldCheck className="w-3.5 h-3.5" />
                {overview.workspace.mode === "JOB_HUNT" ? "Job Hunt" : "Product Marketing"}
              </span>
              <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700 text-xs font-semibold">
                {overview.user.plan_tier}
              </span>
            </div>
            <div className="text-xs text-slate-500 mt-0.5">
              {overview.user.email} • Daily quota: {overview.warmup.sent_today + overview.warmup.queued_today}/
              {overview.warmup.effective_daily_limit}
            </div>
          </div>

          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 self-start sm:self-auto"
          >
            <LogOut className="w-3.5 h-3.5" />
            Sign Out
          </button>
        </div>

        <nav className="max-w-6xl mx-auto px-4 sm:px-6 flex gap-1 overflow-x-auto" aria-label="Dashboard sections">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              type="button"
              onClick={() => setActiveTab(tab.key)}
              className={`px-4 py-2.5 text-sm font-semibold border-b-2 whitespace-nowrap transition ${
                activeTab === tab.key
                  ? "border-indigo-600 text-indigo-700"
                  : "border-transparent text-slate-600 hover:text-slate-900"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </nav>
      </header>

      <main className="max-w-6xl mx-auto px-4 sm:px-6 py-8">
        {loadError && (
          <div role="alert" className="mb-4 rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-900">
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
