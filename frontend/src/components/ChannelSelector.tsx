"use client";

import { useState } from "react";
import { CheckCircle2, MessageSquare, Send, Smartphone } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import { formatChannelName } from "@/lib/labels";
import type {
  ChannelOptionStatus,
  ChannelType,
  SendblueVerifyChallenge,
  TelegramVerifyChallenge,
} from "@/lib/types";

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
      <div className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs">
        <h2 className="text-lg font-semibold text-[#0b0b0c] font-display">
          Pick Your Daily Copilot Channel
        </h2>
        <p className="text-sm text-[#5c5c66] mt-1">
          Your copilot works identically across every messaging app. Choose where you want Morning
          Drops, 5-second approval cards, voice edits, and Reply Prep Briefs delivered.
        </p>
        <div className="mt-3 inline-flex items-center gap-2 text-xs font-semibold text-[#b8c5ff] bg-[#080a0f] border border-[#344054] rounded-full px-3.5 py-1">
          Active Copilot: {formatChannelName(preferredChannel)}
        </div>
      </div>

      {statusMessage && (
        <div className="rounded-2xl bg-[#e6f4ea] border border-[#137333]/15 px-4 py-3 text-sm font-medium text-[#137333]">
          {statusMessage}
        </div>
      )}
      {errorMessage && (
        <div
          role="alert"
          className="rounded-2xl bg-[#fdecea] border border-[#b3261e]/15 px-4 py-3 text-sm font-medium text-[#b3261e]"
        >
          {errorMessage}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {channels.map((ch) => (
          <div
            key={ch.channel}
            className={`bg-white rounded-[20px] border p-5 shadow-2xs flex flex-col justify-between gap-4 ${
              ch.is_preferred
                ? "border-[#3064f2] ring-1 ring-[#3064f2]/40"
                : "border-[#ececec]"
            }`}
          >
            <div>
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-base font-semibold text-[#0b0b0c] flex items-center gap-2">
                    {ch.channel === "sendblue" ? (
                      <Smartphone className="w-4 h-4 text-[#3aa5f6]" />
                    ) : (
                      <MessageSquare className="w-4 h-4 text-[#3064f2]" />
                    )}
                    {ch.label}
                  </h3>
                  <p className="text-xs font-medium text-[#3064f2] mt-1">{ch.region_note}</p>
                </div>
                {ch.is_preferred ? (
                  <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] text-xs font-semibold">
                    <CheckCircle2 className="w-3.5 h-3.5" /> Active
                  </span>
                ) : ch.connected ? (
                  <span className="px-2.5 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] text-xs font-semibold">
                    Connected
                  </span>
                ) : ch.status === "coming_soon" ? (
                  <span className="px-2.5 py-0.5 rounded-full bg-[#f5f4f1] text-[#5c5c66] text-xs font-semibold">
                    Coming soon
                  </span>
                ) : null}
              </div>

              <p className="text-xs text-[#5c5c66] mt-2">{ch.cost_note}</p>
              {ch.detail && (
                <p className="text-xs font-mono text-[#5c5c66] mt-1">Handle: {ch.detail}</p>
              )}
            </div>

            <div className="flex flex-wrap gap-2">
              {ch.channel === "slack" && !ch.connected && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleSlackInstall}
                  className="rounded-xl bg-[#080a0f] px-3.5 py-2 text-xs font-semibold text-white hover:bg-[#192232] transition cursor-pointer"
                >
                  Add to Slack
                </button>
              )}
              {ch.channel === "sendblue" && (
                <button
                  type="button"
                  disabled={busy}
                  aria-label="Get iMessage verification code"
                  onClick={handleSendblueVerify}
                  className="imessage-blue rounded-xl px-3.5 py-2 text-xs font-semibold text-white hover:brightness-105 transition cursor-pointer"
                >
                  Get Text Verification Code
                </button>
              )}
              {ch.channel === "telegram" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={handleTelegramVerify}
                  className="rounded-xl bg-[#080a0f] px-3.5 py-2 text-xs font-semibold text-white hover:bg-[#192232] transition cursor-pointer"
                >
                  Link Telegram Bot
                </button>
              )}
              {ch.connected && !ch.is_preferred && ch.status !== "coming_soon" && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleSelectPreferred(ch.channel)}
                  className="rounded-xl border border-[#3064f2]/35 px-3.5 py-2 text-xs font-semibold text-[#3064f2] hover:bg-[#3064f2]/[0.05] transition cursor-pointer"
                >
                  Set as Active Copilot
                </button>
              )}
            </div>
          </div>
        ))}
      </div>

      {sendblueChallenge && (
        <div className="obsidian-card-elevated text-white p-6 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="text-sm font-semibold text-white">
              Link iMessage / RCS
            </div>
            <span className="imessage-blue px-2.5 py-0.5 rounded-full text-[11px] font-semibold text-white">
              iMessage Ready
            </span>
          </div>
          <p className="text-sm text-slate-300">{sendblueChallenge.instructions}</p>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <span className="px-3.5 py-2 rounded-xl bg-[#080a0f] border border-[#344054] font-mono text-lg font-bold tracking-widest text-[#f5c46b]">
              {sendblueChallenge.code}
            </span>
            <span className="text-xs font-mono text-slate-300">
              Number: {sendblueChallenge.dedicated_number}
            </span>
            {sendblueChallenge.sms_uri && (
              <a
                href={sendblueChallenge.sms_uri}
                className="imessage-blue inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold text-white hover:brightness-105 transition"
              >
                <Send className="w-3.5 h-3.5" />
                Open in Messages
              </a>
            )}
          </div>
        </div>
      )}

      {telegramChallenge && (
        <div className="bg-white border border-[#ececec] rounded-[20px] p-5 space-y-2 shadow-2xs">
          <div className="text-sm font-semibold text-[#0b0b0c]">Link Telegram Bot</div>
          <p className="text-sm text-[#5c5c66]">
            Send{" "}
            <code className="font-mono bg-[#f5f4f1] border border-[#ececec] px-2 py-0.5 rounded text-[#0b0b0c]">
              {telegramChallenge.command}
            </code>{" "}
            to your Telegram bot to bind this workspace.
          </p>
          {telegramChallenge.deep_link && (
            <a
              href={telegramChallenge.deep_link}
              target="_blank"
              rel="noreferrer"
              className="btn-cobalt inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold text-white"
            >
              Open Telegram Deep Link
            </a>
          )}
        </div>
      )}
    </div>
  );
}
