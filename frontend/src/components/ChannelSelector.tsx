"use client";

import { useState } from "react";
import { CheckCircle2, MessageSquare, Send, Smartphone } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type {
  ChannelOptionStatus,
  ChannelType,
  SendblueVerifyChallenge,
  TelegramVerifyChallenge,
} from "@/lib/types";

interface ChannelSelectorProps {
  token: string | null;
  userId: string;
  workspaceId: string;
  preferredChannel: ChannelType;
  channels: ChannelOptionStatus[];
  onRefresh: () => Promise<void>;
}

export function ChannelSelector({
  token,
  userId,
  workspaceId,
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
  const [busy, setBusy] = useState(false);

  async function handleSelectPreferred(channel: ChannelType) {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      await apiClient.selectChannel(token, channel);
      setStatusMessage(`Active daily copilot set to ${channel.toUpperCase()}.`);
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
        err instanceof ApiError ? err.message : "Could not generate Sendblue Verify code."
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
      const { install_url } = await apiClient.getSlackInstallUrl(userId, workspaceId);
      window.location.assign(install_url);
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not start Slack OAuth.");
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs">
        <h2 className="text-lg font-semibold text-slate-900">
          Pick Your Daily Copilot Channel
        </h2>
        <p className="text-sm text-slate-600 mt-1">
          The exact same LangGraph outreach brain runs across every transport. Choose where you want
          Morning Drops, 5-second approval cards, voice edits, and Reply Prep Briefs delivered.
        </p>
        <div className="mt-3 inline-flex items-center gap-2 text-xs font-semibold text-indigo-700 bg-indigo-50 border border-indigo-200 rounded-full px-3 py-1">
          Active Copilot: {preferredChannel.toUpperCase()}
        </div>
      </div>

      {statusMessage && (
        <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-3 text-sm text-emerald-900">
          {statusMessage}
        </div>
      )}
      {errorMessage && (
        <div role="alert" className="rounded-xl bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-700">
          {errorMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {channels.map((ch) => (
          <div
            key={ch.channel}
            className={`bg-white rounded-2xl border p-5 shadow-xs flex flex-col justify-between gap-4 ${
              ch.is_preferred ? "border-indigo-500 ring-1 ring-indigo-500" : "border-slate-200"
            }`}
          >
            <div>
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-base font-semibold text-slate-900 flex items-center gap-2">
                    {ch.channel === "sendblue" ? (
                      <Smartphone className="w-4 h-4 text-sky-600" />
                    ) : (
                      <MessageSquare className="w-4 h-4 text-indigo-600" />
                    )}
                    {ch.label}
                  </h3>
                  <p className="text-xs font-medium text-indigo-700 mt-1">{ch.region_note}</p>
                </div>
                {ch.is_preferred ? (
                  <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-indigo-100 text-indigo-800 text-xs font-semibold">
                    <CheckCircle2 className="w-3.5 h-3.5" /> Active
                  </span>
                ) : ch.connected ? (
                  <span className="px-2.5 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-xs font-semibold">
                    Connected
                  </span>
                ) : ch.status === "coming_soon" ? (
                  <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-600 text-xs font-semibold">
                    Phase 3
                  </span>
                ) : null}
              </div>

              <p className="text-xs text-slate-600 mt-2">{ch.cost_note}</p>
              {ch.detail && (
                <p className="text-xs font-mono text-slate-500 mt-1">Handle: {ch.detail}</p>
              )}
            </div>

            <div className="flex flex-wrap gap-2">
              {ch.channel === "slack" && !ch.connected && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleSlackInstall}
                  className="rounded-lg bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white hover:bg-slate-800"
                >
                  Add to Slack
                </button>
              )}
              {ch.channel === "sendblue" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleSendblueVerify}
                  className="rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-500"
                >
                  Generate Sendblue Verify Code
                </button>
              )}
              {ch.channel === "telegram" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleTelegramVerify}
                  className="rounded-lg bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white hover:bg-slate-800"
                >
                  Link Telegram Bot
                </button>
              )}
              {ch.connected && !ch.is_preferred && ch.status !== "coming_soon" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleSelectPreferred(ch.channel)}
                  className="rounded-lg border border-indigo-300 px-3.5 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-50"
                >
                  Set as Active Copilot
                </button>
              )}
            </div>
          </div>
        ))}
      </div>

      {sendblueChallenge && (
        <div className="bg-sky-50 border border-sky-200 rounded-2xl p-5 space-y-2">
          <div className="text-sm font-semibold text-sky-950">
            Inbound-First Sendblue Verify (iMessage / RCS)
          </div>
          <p className="text-sm text-sky-900">{sendblueChallenge.instructions}</p>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <span className="px-3 py-1.5 rounded-lg bg-white border border-sky-300 font-mono text-lg font-bold tracking-widest text-sky-950">
              {sendblueChallenge.code}
            </span>
            <span className="text-xs font-mono text-sky-900">
              Number: {sendblueChallenge.dedicated_number}
            </span>
            {sendblueChallenge.sms_uri && (
              <a
                href={sendblueChallenge.sms_uri}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-700 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-600"
              >
                <Send className="w-3.5 h-3.5" />
                Open in Messages
              </a>
            )}
          </div>
        </div>
      )}

      {telegramChallenge && (
        <div className="bg-slate-100 border border-slate-300 rounded-2xl p-5 space-y-2">
          <div className="text-sm font-semibold text-slate-900">Link Telegram Bot</div>
          <p className="text-sm text-slate-700">
            Send <code className="font-mono bg-white px-2 py-0.5 rounded">{telegramChallenge.command}</code> to your Telegram bot to bind this workspace.
          </p>
          {telegramChallenge.deep_link && (
            <a
              href={telegramChallenge.deep_link}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white"
            >
              Open Telegram Deep Link
            </a>
          )}
        </div>
      )}
    </div>
  );
}
