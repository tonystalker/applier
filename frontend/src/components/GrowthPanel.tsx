"use client";

import { useEffect, useState } from "react";
import {
  Check,
  Copy,
  Download,
  ExternalLink,
  Gift,
  LockOpen,
  Radar,
  Share2,
  Sparkles,
} from "lucide-react";
import { ApiError, apiClient } from "@/lib/api";
import type {
  PublicDigestResponse,
  ReferralInfoResponse,
  ReplyReceiptResponse,
  UnlockedStartupContact,
  WorkspaceMode,
} from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { CopyField } from "./ui/copy-field";
import { Input } from "./ui/input";
import { Spotlight } from "./ui/spotlight";

interface GrowthPanelProps {
  token: string | null;
  workspaceMode: WorkspaceMode;
  onRefresh: () => Promise<void>;
}

export function GrowthPanel({ token, workspaceMode, onRefresh }: GrowthPanelProps) {
  const [digest, setDigest] = useState<PublicDigestResponse | null>(null);
  const [unlockedMap, setUnlockedMap] = useState<Record<string, UnlockedStartupContact>>({});
  const [referrals, setReferrals] = useState<ReferralInfoResponse | null>(null);
  const [receipt, setReceipt] = useState<ReplyReceiptResponse | null>(null);
  const [redeemCodeInput, setRedeemCodeInput] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copiedReceipt, setCopiedReceipt] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const isMarketing = workspaceMode === "PRODUCT_MARKETING";

  useEffect(() => {
    let active = true;
    async function loadGrowth() {
      try {
        const [dRes, rRes, recRes] = await Promise.all([
          apiClient.getPublicDigest(8).catch(() => null),
          apiClient.getReferrals(token).catch(() => null),
          apiClient.getReplyReceipt(token, 30).catch(() => null),
        ]);
        if (!active) return;
        if (dRes) setDigest(dRes);
        if (rRes) setReferrals(rRes);
        if (recRes) setReceipt(recRes);
      } catch {
        // leave empty gracefully
      }
    }
    void loadGrowth();
    return () => {
      active = false;
    };
  }, [token]);

  async function handleUnlockStartup(startupId: string) {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusyId(startupId);
    try {
      const unlocked = await apiClient.unlockDigestStartup(token, startupId, true);
      setUnlockedMap((prev) => ({ ...prev, [startupId]: unlocked }));
      setStatusMessage(
        unlocked.contact_email
          ? `Unlocked ${unlocked.contact_name ?? "founder"} at ${unlocked.company_name} and added to your Ledger.`
          : `Unlocked ${unlocked.company_name} and queued verified contact lookup.`
      );
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not unlock founder contact.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleRedeemCode(e: React.FormEvent) {
    e.preventDefault();
    const cleaned = redeemCodeInput.trim().toUpperCase();
    if (!cleaned) return;
    setErrorMessage(null);
    setStatusMessage(null);
    setBusyId("redeem");
    try {
      const res = await apiClient.redeemReferral(token, cleaned);
      setRedeemCodeInput("");
      setStatusMessage(
        res.status === "already_redeemed"
          ? "Referral reward was already claimed on this account."
          : `Credited ${res.referee_bonus_days} free days to your balance.`
      );
      const updated = await apiClient.getReferrals(token);
      setReferrals(updated);
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not apply referral code.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleCopyReceipt() {
    if (!receipt) return;
    try {
      await navigator.clipboard.writeText(receipt.receipt.share_text);
      setCopiedReceipt(true);
      window.setTimeout(() => setCopiedReceipt(false), 1800);
    } catch {
      setErrorMessage("Could not copy receipt text.");
    }
  }

  async function handleDownloadSvg() {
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
      setErrorMessage("Could not download Reply Receipt card.");
    }
  }

  return (
    <div className="space-y-6">
      {statusMessage && <Alert variant="success">{statusMessage}</Alert>}
      {errorMessage && (
        <Alert variant="danger" role="alert">
          {errorMessage}
        </Alert>
      )}

      {/* Top Grid: Anonymized Reply Receipt + Referral Deep Link */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card
          variant="obsidianElevated"
          className="relative overflow-hidden p-6 space-y-4 text-white"
        >
          <Spotlight size={240} />
          <div className="relative z-10 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-wider text-[var(--cobalt-tint)]">
              <Share2 className="w-4 h-4" />
              <span>One-Tap Reply Receipt</span>
            </div>
            <Badge variant="darkGold">Anonymized</Badge>
          </div>
          {receipt ? (
            <div className="relative z-10 space-y-4">
              <div className="text-xl font-bold font-display text-white">
                {receipt.receipt.headline}
              </div>
              <div className="grid grid-cols-3 gap-2.5 text-xs tabular-nums">
                <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] p-3">
                  <div className="text-slate-400">Sent</div>
                  <div className="text-lg font-bold text-white mt-0.5">
                    {receipt.receipt.emails_sent}
                  </div>
                </div>
                <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] p-3">
                  <div className="text-slate-400">Replies</div>
                  <div className="text-lg font-bold text-emerald-300 mt-0.5">
                    {receipt.receipt.replies_received}
                  </div>
                </div>
                <div className="rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] p-3">
                  <div className="text-slate-400">Reply Rate</div>
                  <div className="text-lg font-bold text-[var(--gold-accent)] mt-0.5">
                    {receipt.receipt.reply_rate_pct.toFixed(1)}%
                  </div>
                </div>
              </div>
              <p className="text-xs text-slate-300 leading-relaxed">{receipt.receipt.share_text}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  size="sm"
                  onClick={handleCopyReceipt}
                  className="rounded-xl"
                >
                  {copiedReceipt ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  {copiedReceipt ? "Copied Share Post" : "Copy Share Post"}
                </Button>
                <Button
                  type="button"
                  variant="outlineDark"
                  size="sm"
                  onClick={handleDownloadSvg}
                  className="rounded-xl"
                >
                  <Download className="w-3.5 h-3.5" />
                  Download Receipt Card
                </Button>
              </div>
            </div>
          ) : (
            <p className="relative z-10 text-sm text-slate-300">
              Send your first approved outreach email to generate your shareable Reply Receipt.
            </p>
          )}
        </Card>

        <Card className="p-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-lg font-semibold text-[var(--ink-primary)] flex items-center gap-2 font-display">
              <Gift className="w-5 h-5 text-[var(--cobalt-600)]" />
              Referral Deep Link
            </h2>
            {referrals && (
              <Badge variant="success">{referrals.bonus_days_balance} free days banked</Badge>
            )}
          </div>
          <p className="text-sm text-[var(--ink-secondary)]">
            {referrals
              ? `Give a friend ${referrals.referee_bonus_days} free days and earn ${referrals.referrer_bonus_days} free days plus ${referrals.affiliate_commission_pct}% partner credit when they join.`
              : "Share your personal invite link so both you and your friend receive free outreach days."}
          </p>

          {referrals && (
            <div className="space-y-3">
              <CopyField
                value={referrals.referral_url}
                label="Copy invite link"
                variant="stone"
                className="text-xs"
              />
              <div className="text-xs text-[var(--ink-secondary)] tabular-nums">
                Invite code: <span className="font-mono font-semibold">{referrals.referral_code}</span>{" "}
                • {referrals.referrals_count} friend(s) joined
              </div>
              {!referrals.has_redeemed_referral && (
                <form onSubmit={handleRedeemCode} className="flex gap-2 pt-1">
                  <Input
                    type="text"
                    value={redeemCodeInput}
                    onChange={(e) => setRedeemCodeInput(e.target.value)}
                    placeholder="Have a friend's invite code?"
                    className="flex-1 uppercase font-mono text-xs"
                  />
                  <Button
                    type="submit"
                    variant="obsidian"
                    size="sm"
                    disabled={busyId === "redeem"}
                    className="rounded-xl"
                  >
                    Redeem
                  </Button>
                </form>
              )}
            </div>
          )}
        </Card>
      </div>

      {/* Daily Public Startup Digest with 1-Click Founder Unlock */}
      <Card variant={isMarketing ? "obsidian" : "light"} className="p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
          <div>
            <h2
              className={`text-lg font-semibold flex items-center gap-2 font-display ${
                isMarketing ? "text-white" : "text-[var(--ink-primary)]"
              }`}
            >
              <Radar className="w-5 h-5 text-[var(--cobalt-600)]" />
              Hiring &amp; Funded Startups Today
            </h2>
            <p
              className={`text-sm mt-0.5 ${
                isMarketing ? "text-slate-300" : "text-[var(--ink-secondary)]"
              }`}
            >
              Freshly funded and hiring companies. Founder names stay blurred until you click Unlock
              to add them to your workspace.
            </p>
          </div>
          {digest && <Badge variant="peach">{digest.date_label}</Badge>}
        </div>

        {!digest || digest.items.length === 0 ? (
          <p className="text-sm text-[var(--ink-secondary)]">
            Today&apos;s startup digest populates automatically as new funding and launch signals
            arrive.
          </p>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {digest.items.map((item) => {
              const unlocked = unlockedMap[item.startup_id];
              return (
                <div
                  key={item.startup_id}
                  className={`rounded-2xl border p-4 space-y-2.5 ${
                    isMarketing
                      ? "bg-[var(--obsidian-950)]/80 border-[var(--obsidian-border)] text-slate-200"
                      : "bg-[var(--surface-input)] border-[var(--border-subtle)]"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div
                        className={`font-semibold text-sm ${
                          isMarketing ? "text-white" : "text-[var(--ink-primary)]"
                        }`}
                      >
                        {item.company_name}
                      </div>
                      <div className="text-xs text-[var(--ink-muted)] font-mono">
                        {item.domain}
                        {item.location ? ` • ${item.location}` : ""}
                      </div>
                    </div>
                    {item.funding_stage && <Badge variant="darkLavender">{item.funding_stage}</Badge>}
                  </div>

                  {item.funding_summary && (
                    <p
                      className={`text-xs ${
                        isMarketing ? "text-slate-300" : "text-[var(--ink-secondary)]"
                      }`}
                    >
                      {item.funding_summary}
                    </p>
                  )}

                  {unlocked ? (
                    <div className="rounded-xl bg-emerald-950/20 border border-emerald-500/30 p-3 text-xs space-y-1">
                      <div className="font-semibold text-emerald-700 dark:text-emerald-300 flex items-center gap-1.5">
                        <Sparkles className="w-3.5 h-3.5" />
                        {unlocked.contact_name ?? "Verified Contact"}
                        {unlocked.contact_role ? ` (${unlocked.contact_role})` : ""}
                      </div>
                      {unlocked.contact_email && (
                        <div className="font-mono text-[var(--ink-primary)]">
                          {unlocked.contact_email}
                        </div>
                      )}
                      {unlocked.email_source && (
                        <a
                          href={unlocked.email_source}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-[var(--cobalt-600)] hover:underline"
                        >
                          Source <ExternalLink className="w-3 h-3" />
                        </a>
                      )}
                    </div>
                  ) : (
                    <div className="flex items-center justify-between gap-2 pt-1">
                      <div className="text-xs">
                        <span className="font-medium select-none blur-[2px]">
                          {item.founder_blurred_name}
                        </span>{" "}
                        <span className="text-[var(--ink-secondary)]">
                          • {item.founder_role ?? "Founder"} ({item.email_preview})
                        </span>
                      </div>
                      <Button
                        type="button"
                        size="sm"
                        variant="cobaltOutline"
                        disabled={busyId === item.startup_id}
                        onClick={() => handleUnlockStartup(item.startup_id)}
                        className="rounded-xl shrink-0"
                      >
                        <LockOpen className="w-3.5 h-3.5" />
                        {busyId === item.startup_id ? "Unlocking..." : "1-Click Unlock"}
                      </Button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
