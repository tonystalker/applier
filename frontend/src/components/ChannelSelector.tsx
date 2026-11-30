"use client";

import { useState } from "react";
import { Check, CheckCircle2, Copy, Globe, MessageSquare, Send, Smartphone } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import { formatChannelName } from "@/lib/labels";
import type {
  ChannelOptionStatus,
  ChannelType,
  SendblueVerifyChallenge,
  TelegramVerifyChallenge,
} from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";

interface ChannelSelectorProps {
  token: string | null;
  preferredChannel: ChannelType;
  channels: ChannelOptionStatus[];
  onRefresh: () => Promise<void>;
}

export function ChannelSelector({
  token,
  preferredChannel,
  channels,
  onRefresh,
}: ChannelSelectorProps) {
  const [sendblueChallenge, setSendblueChallenge] =
    useState<SendblueVerifyChallenge | null>(null);
  const [telegramChallenge, setTelegramChallenge] =
    useState<TelegramVerifyChallenge | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [copiedCode, setCopiedCode] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function handleCopyCode(value: string) {
    try {
      await navigator.clipboard?.writeText(value);
      setCopiedCode(value);
      setTimeout(() => setCopiedCode((prev) => (prev === value ? null : prev)), 2000);
    } catch {
      // ignore clipboard errors in restricted environments
    }
  }

  async function handleSelectPreferred(channel: ChannelType) {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      await apiClient.selectChannel(token, channel);
      setStatusMessage(`Active daily copilot set to ${formatChannelName(channel)}.`);
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not switch channel.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSendblueVerify() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const challenge = await apiClient.issueSendblueVerifyCode(token);
      setSendblueChallenge(challenge);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not generate verification code."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleTelegramVerify() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const challenge = await apiClient.issueTelegramVerifyCode(token);
      setTelegramChallenge(challenge);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not generate Telegram code."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleSlackInstall() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const { install_url } = await apiClient.getSlackInstallUrl(token);
      window.location.assign(install_url);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not start Slack connection."
      );
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-6">
        <h2 className="text-lg font-semibold text-[var(--ink-primary)] font-display">
          Pick Your Daily Copilot Channel
        </h2>
        <p className="text-sm text-[var(--ink-secondary)] mt-1">
          Your copilot works identically across every messaging app. Choose where you want Morning
          Drops, 5-second approval cards, voice edits, and Reply Prep Briefs delivered.
        </p>
        <Badge variant="obsidian" className="mt-3 px-3.5 py-1 text-xs text-[var(--cobalt-tint)]">
          Active Copilot: {formatChannelName(preferredChannel)}
        </Badge>
      </Card>

      {statusMessage && <Alert variant="success">{statusMessage}</Alert>}
      {errorMessage && (
        <Alert variant="danger" role="alert">
          {errorMessage}
        </Alert>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {channels.map((ch) => (
          <Card
            key={ch.channel}
            className={`p-5 flex flex-col justify-between gap-4 ${
              ch.is_preferred
                ? "border-[var(--cobalt-600)] ring-1 ring-[var(--cobalt-600)]/40"
                : ""
            }`}
          >
            <div>
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-base font-semibold text-[var(--ink-primary)] flex items-center gap-2">
                    {ch.channel === "sendblue" ? (
                      <Smartphone className="w-4 h-4 text-[var(--imessage-500)]" />
                    ) : ch.channel === "telegram" ? (
                      <Send className="w-4 h-4 text-[var(--cobalt-600)]" />
                    ) : ch.channel === "web" ? (
                      <Globe className="w-4 h-4 text-[var(--cobalt-600)]" />
                    ) : (
                      <MessageSquare className="w-4 h-4 text-[var(--cobalt-600)]" />
                    )}
                    {ch.label}
                  </h3>
                  <p className="text-xs font-medium text-[var(--cobalt-600)] mt-1">
                    {ch.region_note}
                  </p>
                </div>
                {ch.is_preferred ? (
                  <Badge variant="success">
                    <CheckCircle2 className="w-3.5 h-3.5" /> Active
                  </Badge>
                ) : ch.connected ? (
                  <Badge variant="success">Connected</Badge>
                ) : ch.status === "coming_soon" ? (
                  <Badge variant="neutral">Coming soon</Badge>
                ) : null}
              </div>

              <p className="text-xs text-[var(--ink-secondary)] mt-2">{ch.cost_note}</p>
              {ch.detail && (
                <p className="text-xs font-mono text-[var(--ink-secondary)] mt-1">
                  {ch.channel === "sendblue" && !ch.connected ? "Text code to" : "Handle"}: {ch.detail}
                </p>
              )}
            </div>

            <div className="flex flex-wrap gap-2">
              {ch.channel === "slack" && !ch.connected && (
                <Button
                  type="button"
                  variant="obsidian"
                  size="sm"
                  disabled={busy}
                  onClick={handleSlackInstall}
                  className="rounded-xl px-3.5 py-2"
                >
                  Add to Slack
                </Button>
              )}
              {ch.channel === "sendblue" && (
                <Button
                  type="button"
                  variant="imessage"
                  size="sm"
                  disabled={busy}
                  aria-label="Get iMessage verification code"
                  onClick={handleSendblueVerify}
                  className="rounded-xl px-3.5 py-2"
                >
                  Get Text Verification Code
                </Button>
              )}
              {ch.channel === "telegram" && (
                <Button
                  type="button"
                  variant="obsidian"
                  size="sm"
                  disabled={busy}
                  onClick={handleTelegramVerify}
                  className="rounded-xl px-3.5 py-2"
                >
                  Link Telegram Bot
                </Button>
              )}
              {ch.connected && !ch.is_preferred && ch.status !== "coming_soon" && (
                <Button
                  type="button"
                  variant="cobaltOutline"
                  size="sm"
                  disabled={busy}
                  onClick={() => handleSelectPreferred(ch.channel)}
                  className="rounded-xl px-3.5 py-2"
                >
                  Set as Active Copilot
                </Button>
              )}
            </div>
          </Card>
        ))}
      </div>

      {sendblueChallenge && (
        <Card variant="obsidianElevated" className="p-6 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-white">Link iMessage / RCS</div>
            <Badge variant="imessage">iMessage Ready</Badge>
          </div>
          <p className="text-sm text-slate-300">{sendblueChallenge.instructions}</p>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <span className="px-3.5 py-2 rounded-xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] font-mono text-lg font-bold tracking-widest text-[var(--gold-accent)]">
              {sendblueChallenge.code}
            </span>
            <Button
              type="button"
              variant="outlineDark"
              size="sm"
              onClick={() => void handleCopyCode(sendblueChallenge.code)}
              className="rounded-xl"
            >
              {copiedCode === sendblueChallenge.code ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-300" />
                  Copied
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5" />
                  Copy code
                </>
              )}
            </Button>
            <span className="text-xs font-mono text-slate-300">
              Number: {sendblueChallenge.dedicated_number}
            </span>
            {sendblueChallenge.sms_uri && (
              <Button asChild variant="imessage" size="sm" className="rounded-xl px-4 py-2">
                <a href={sendblueChallenge.sms_uri}>
                  <Send className="w-3.5 h-3.5" />
                  Open in Messages
                </a>
              </Button>
            )}
          </div>
        </Card>
      )}

      {telegramChallenge && (
        <Card className="p-5 space-y-2">
          <div className="text-sm font-semibold text-[var(--ink-primary)]">Link Telegram Bot</div>
          <p className="text-sm text-[var(--ink-secondary)]">
            Send{" "}
            <code className="font-mono bg-[var(--surface-stone)] border border-[var(--border-subtle)] px-2 py-0.5 rounded text-[var(--ink-primary)]">
              {telegramChallenge.command}
            </code>{" "}
            to your Telegram bot to bind this workspace.
          </p>
          {telegramChallenge.deep_link && (
            <Button asChild size="sm" className="rounded-xl px-3.5 py-2">
              <a href={telegramChallenge.deep_link} target="_blank" rel="noreferrer">
                Open Telegram Deep Link
              </a>
            </Button>
          )}
        </Card>
      )}
    </div>
  );
}
