"use client";

import { useState } from "react";
import { CheckCircle2, Globe, MessageSquare, Send, ShieldCheck, Smartphone } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import { formatChannelName } from "@/lib/labels";
import type {
  ChannelOptionStatus,
  ChannelType,
  RCSVerifyChallenge,
  SendblueVerifyChallenge,
  TelegramVerifyChallenge,
  WhatsAppVerifyChallenge,
} from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { CopyField } from "./ui/copy-field";
import { Spotlight } from "./ui/spotlight";
import { StatusIndicator } from "./ui/status-indicator";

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
  const [whatsappChallenge, setWhatsappChallenge] =
    useState<WhatsAppVerifyChallenge | null>(null);
  const [rcsChallenge, setRcsChallenge] = useState<RCSVerifyChallenge | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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

  async function handleWhatsAppVerify() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const challenge = await apiClient.issueWhatsAppVerifyCode(token);
      setWhatsappChallenge(challenge);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not generate WhatsApp verification code."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleRCSVerify() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const challenge = await apiClient.issueRCSVerifyCode(token);
      setRcsChallenge(challenge);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not generate RCS verification code."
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
                    ) : ch.channel === "rcs" ? (
                      <ShieldCheck className="w-4 h-4 text-[var(--cobalt-600)]" />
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
                    <StatusIndicator state="active" size="sm" />
                    <CheckCircle2 className="w-3.5 h-3.5" /> Active
                  </Badge>
                ) : ch.connected ? (
                  <Badge variant="success">
                    <StatusIndicator state="active" size="sm" />
                    Connected
                  </Badge>
                ) : ch.status === "coming_soon" ? (
                  <Badge variant="neutral">Coming soon</Badge>
                ) : (
                  <Badge variant="neutral">
                    <StatusIndicator state="idle" size="sm" />
                    Ready
                  </Badge>
                )}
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
              {ch.channel === "whatsapp" && ch.status !== "coming_soon" && (
                <Button
                  type="button"
                  variant="obsidian"
                  size="sm"
                  disabled={busy}
                  aria-label="Get WhatsApp verification code"
                  onClick={handleWhatsAppVerify}
                  className="rounded-xl px-3.5 py-2"
                >
                  Link WhatsApp Business
                </Button>
              )}
              {ch.channel === "rcs" && (
                <Button
                  type="button"
                  variant="obsidian"
                  size="sm"
                  disabled={busy}
                  aria-label="Get RCS verification code"
                  onClick={handleRCSVerify}
                  className="rounded-xl px-3.5 py-2"
                >
                  Link Branded RCS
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
        <Card variant="obsidianElevated" className="relative overflow-hidden p-6 space-y-3">
          <Spotlight size={220} />
          <div className="relative z-10 flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-white">Link iMessage / RCS</div>
            <Badge variant="imessage">iMessage Ready</Badge>
          </div>
          <p className="relative z-10 text-sm text-slate-300">{sendblueChallenge.instructions}</p>
          <div className="relative z-10 flex flex-wrap items-center gap-3 pt-1">
            <CopyField value={sendblueChallenge.code} label="Copy code" variant="dark" />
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
        <Card className="p-5 space-y-3">
          <div className="text-sm font-semibold text-[var(--ink-primary)]">Link Telegram Bot</div>
          <p className="text-sm text-[var(--ink-secondary)]">
            Copy and send this command to your Telegram bot to bind this workspace:
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <CopyField
              value={telegramChallenge.command}
              label="Copy command"
              variant="stone"
              className="text-xs"
            />
            {telegramChallenge.deep_link && (
              <Button asChild size="sm" className="rounded-xl px-3.5 py-2">
                <a href={telegramChallenge.deep_link} target="_blank" rel="noreferrer">
                  Open Telegram Deep Link
                </a>
              </Button>
            )}
          </div>
        </Card>
      )}

      {whatsappChallenge && (
        <Card variant="obsidianElevated" className="relative overflow-hidden p-6 space-y-3">
          <Spotlight size={220} />
          <div className="relative z-10 flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-white">Link WhatsApp Business</div>
            <Badge variant="success">Scoped Approval Alerts</Badge>
          </div>
          <p className="relative z-10 text-sm text-slate-300">{whatsappChallenge.instructions}</p>
          <div className="relative z-10 flex flex-wrap items-center gap-3 pt-1">
            <CopyField value={whatsappChallenge.code} label="Copy code" variant="dark" />
            <span className="text-xs font-mono text-slate-300">
              Line: {whatsappChallenge.business_number}
            </span>
            {whatsappChallenge.deep_link && (
              <Button asChild size="sm" className="rounded-xl px-4 py-2">
                <a href={whatsappChallenge.deep_link} target="_blank" rel="noreferrer">
                  Open in WhatsApp
                </a>
              </Button>
            )}
          </div>
        </Card>
      )}

      {rcsChallenge && (
        <Card variant="obsidianElevated" className="relative overflow-hidden p-6 space-y-3">
          <Spotlight size={220} />
          <div className="relative z-10 flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-white">Link Branded Carrier RCS</div>
            <Badge variant="darkLavender">Verified Brand Cards</Badge>
          </div>
          <p className="relative z-10 text-sm text-slate-300">{rcsChallenge.instructions}</p>
          <div className="relative z-10 flex flex-wrap items-center gap-3 pt-1">
            <CopyField value={rcsChallenge.code} label="Copy code" variant="dark" />
            <span className="text-xs font-mono text-slate-300">
              Brand: {rcsChallenge.brand_name} ({rcsChallenge.agent_id})
            </span>
          </div>
        </Card>
      )}
    </div>
  );
}
