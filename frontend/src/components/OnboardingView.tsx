"use client";

import { useEffect, useRef, useState } from "react";
import {
  Briefcase,
  CheckCircle2,
  FileText,
  Link as LinkIcon,
  Mail,
  Rocket,
  Trash2,
  Upload,
} from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import { formatGmailScope } from "@/lib/labels";
import type { DashboardOverview, ProofCard, WorkspaceMode } from "@/lib/types";

interface OnboardingViewProps {
  token: string | null;
  overview: DashboardOverview;
  proofCards: ProofCard[];
  onRefresh: () => Promise<void>;
}

export function OnboardingView({
  token,
  overview,
  proofCards,
  onRefresh,
}: OnboardingViewProps) {
  const [includeCalendar, setIncludeCalendar] = useState(false);
  const [linkUrl, setLinkUrl] = useState("");
  const [linkLabel, setLinkLabel] = useState("github");
  const targetRolesKey = overview.profile.target_roles.join(", ");
  const signOffVal = overview.profile.sign_off ?? "";
  const dailyCapStr = String(overview.workspace.daily_cap);
  const timezoneVal = overview.workspace.timezone;

  const [targetRolesInput, setTargetRolesInput] = useState(targetRolesKey);
  const [signOffInput, setSignOffInput] = useState(signOffVal);
  const [dailyCapInput, setDailyCapInput] = useState(dailyCapStr);
  const [timezoneInput, setTimezoneInput] = useState(timezoneVal);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lastSyncedRef = useRef({ targetRolesKey, signOffVal, dailyCapStr, timezoneVal });

  useEffect(() => {
    const prev = lastSyncedRef.current;
    if (
      prev.targetRolesKey !== targetRolesKey ||
      prev.signOffVal !== signOffVal ||
      prev.dailyCapStr !== dailyCapStr ||
      prev.timezoneVal !== timezoneVal
    ) {
      setTargetRolesInput(targetRolesKey);
      setSignOffInput(signOffVal);
      setDailyCapInput(dailyCapStr);
      setTimezoneInput(timezoneVal);
      lastSyncedRef.current = { targetRolesKey, signOffVal, dailyCapStr, timezoneVal };
    }
  }, [targetRolesKey, signOffVal, dailyCapStr, timezoneVal]);

  async function handleModeSwitch(mode: WorkspaceMode) {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      await apiClient.updateWorkspace(token, { mode });
      setStatusMessage(
        mode === "JOB_HUNT"
          ? "Switched to Job Hunt Mode — targeting founders & hiring managers."
          : "Switched to Product Marketing Mode — monitoring launch & intent triggers."
      );
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to switch mode.");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveWorkspaceSettings(e: React.FormEvent) {
    e.preventDefault();
    setErrorMessage(null);
    setBusy(true);
    try {
      const parsedCap = Number.parseInt(dailyCapInput, 10);
      const safeCap = Number.isNaN(parsedCap)
        ? overview.workspace.daily_cap
        : Math.max(0, Math.min(30, parsedCap));
      await apiClient.updateWorkspace(token, {
        daily_cap: safeCap,
        timezone: timezoneInput.trim() || "UTC",
      });
      await apiClient.updateProfile(token, {
        target_roles: targetRolesInput
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        sign_off: signOffInput.trim() || null,
      });
      setStatusMessage("Saved targeting, daily cap, timezone, and sign-off.");
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to save settings.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConnectGmail() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const { authorize_url } = await apiClient.getGmailAuthorizeUrl(token, includeCalendar);
      window.location.assign(authorize_url);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not connect Gmail. Please try again."
      );
      setBusy(false);
    }
  }

  async function handleRevokeGmail() {
    setErrorMessage(null);
    setBusy(true);
    try {
      await apiClient.revokeGmail(token);
      setStatusMessage("Gmail disconnected.");
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not disconnect Gmail.");
    } finally {
      setBusy(false);
    }
  }

  async function handleIngestLink(e: React.FormEvent) {
    e.preventDefault();
    if (!linkUrl.trim()) return;
    setErrorMessage(null);
    setBusy(true);
    try {
      const res = await apiClient.ingestLink(token, linkUrl.trim(), linkLabel);
      setLinkUrl("");
      setStatusMessage(`Saved proof link: ${res.normalized_url}`);
      await onRefresh();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiError ? err.message : "Could not read that link. Please check the URL."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleResumeUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const inputEl = e.currentTarget;
    const file = inputEl.files?.[0];
    if (!file) return;
    setErrorMessage(null);
    setBusy(true);
    try {
      const res = await apiClient.uploadResume(token, file);
      setStatusMessage(
        `Uploaded ${res.resume?.filename ?? file.name} and indexed your highlights.`
      );
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to upload resume PDF.");
    } finally {
      inputEl.value = "";
      setBusy(false);
    }
  }

  async function handleDeleteProof(proofId: string) {
    setErrorMessage(null);
    setBusy(true);
    try {
      await apiClient.deleteProofCard(token, proofId);
      setStatusMessage("Proof card removed.");
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to remove proof card.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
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

      {/* Workspace Mode Switcher */}
      <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-[#0b0b0c] font-display">Workspace Mode</h2>
            <p className="text-sm text-[#5c5c66]">
              One dual-mode engine. Switch between founder Job Hunt outreach and B2B Product Marketing.
            </p>
          </div>
          <div
            className="inline-flex rounded-xl bg-[#f5f4f1] border border-[#ececec] p-1"
            role="group"
            aria-label="Workspace mode switcher"
          >
            <button
              type="button"
              disabled={busy}
              onClick={() => handleModeSwitch("JOB_HUNT")}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold transition cursor-pointer ${
                overview.workspace.mode === "JOB_HUNT"
                  ? "bg-[#080a0f] text-white shadow-xs"
                  : "text-[#5c5c66] hover:text-[#0b0b0c]"
              }`}
            >
              <Briefcase className="w-4 h-4" />
              Job Hunt
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => handleModeSwitch("PRODUCT_MARKETING")}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold transition cursor-pointer ${
                overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "bg-[#080a0f] text-white shadow-xs"
                  : "text-[#5c5c66] hover:text-[#0b0b0c]"
              }`}
            >
              <Rocket className="w-4 h-4" />
              Product Marketing
            </button>
          </div>
        </div>
      </section>

      {/* Gmail OAuth Connect + Onboarding Completeness */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-[#0b0b0c] flex items-center gap-2 font-display">
                <Mail className="w-5 h-5 text-[#3064f2]" />
                Gmail Connection
              </h2>
              <p className="text-sm text-[#5c5c66] mt-1">
                Sends directly from your real Gmail with automatic warm-up limits and encrypted
                access.
              </p>
            </div>
            <span
              className={`px-2.5 py-1 rounded-full text-xs font-semibold shrink-0 ${
                overview.gmail.connected
                  ? "bg-[#e6f4ea] text-[#137333]"
                  : "bg-[#feefc3] text-[#8a5300]"
              }`}
            >
              {overview.gmail.connected ? "Connected" : "Not Connected"}
            </span>
          </div>

          {overview.gmail.connected ? (
            <div className="rounded-2xl bg-[#f5f4f1] border border-[#ececec] p-4 text-sm space-y-2.5">
              <div className="font-semibold text-[#0b0b0c]">
                Account: {overview.gmail.account_email}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(overview.gmail.scopes.length > 0
                  ? overview.gmail.scopes.map(formatGmailScope)
                  : ["Send emails", "Read replies"]
                ).map((perm) => (
                  <span
                    key={perm}
                    className="px-2.5 py-0.5 rounded-full bg-white border border-[#ececec] text-[11px] font-medium text-[#5c5c66]"
                  >
                    {perm}
                  </span>
                ))}
              </div>
              <button
                type="button"
                onClick={handleRevokeGmail}
                disabled={busy}
                className="mt-1 px-3 py-1.5 rounded-xl border border-[#b3261e]/25 bg-white text-xs font-semibold text-[#b3261e] hover:bg-[#fdecea] transition cursor-pointer"
              >
                Disconnect Gmail
              </button>
            </div>
          ) : (
            <div className="space-y-3">
              <label className="flex items-center gap-2 text-sm text-[#5c5c66]">
                <input
                  type="checkbox"
                  checked={includeCalendar}
                  onChange={(e) => setIncludeCalendar(e.target.checked)}
                  className="rounded border-[#dcdad4]"
                />
                Include read-only Google Calendar slots for 60s Reply Prep Briefs
              </label>
              <button
                type="button"
                onClick={handleConnectGmail}
                disabled={busy}
                className="btn-cobalt inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold text-white cursor-pointer"
              >
                <Mail className="w-4 h-4" />
                Connect Gmail Safely
              </button>
            </div>
          )}
        </section>

        <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-semibold text-[#0b0b0c] font-display">
              Onboarding Readiness
            </h2>
            <span className="text-xs font-semibold text-[#5c5c66] tabular-nums">
              {overview.onboarding.is_complete
                ? "Ready for Morning Drops"
                : `${overview.onboarding.missing_fields.length} item(s) remaining`}
            </span>
          </div>
          {overview.onboarding.is_complete ? (
              <div className="flex items-center gap-2 text-sm text-[#137333] bg-[#e6f4ea] border border-[#137333]/15 rounded-2xl p-4 font-medium">
              <CheckCircle2 className="w-5 h-5 shrink-0" />
              <span>Profile, proof links, and email sign-off are ready.</span>
            </div>
          ) : (
            <div className="rounded-2xl bg-[#f5f4f1] border border-[#ececec] p-4 text-sm text-[#0b0b0c] whitespace-pre-line">
              {overview.onboarding.prompt_message ||
                `Missing fields: ${overview.onboarding.missing_fields.join(", ")}`}
            </div>
          )}

          <form onSubmit={handleSaveWorkspaceSettings} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="sm:col-span-2">
              <label
                htmlFor="ob-target-roles"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                {overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "Target ICP / Buyer Personas (comma-separated)"
                  : "Target Roles (comma-separated)"}
              </label>
              <input
                id="ob-target-roles"
                type="text"
                value={targetRolesInput}
                onChange={(e) => setTargetRolesInput(e.target.value)}
                placeholder="Founding Engineer, Backend Engineer"
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="ob-daily-cap"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Daily Send Limit
              </label>
              <input
                id="ob-daily-cap"
                type="number"
                min={0}
                max={30}
                value={dailyCapInput}
                onChange={(e) => setDailyCapInput(e.target.value)}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm tabular-nums focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="ob-timezone"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Timezone
              </label>
              <input
                id="ob-timezone"
                type="text"
                value={timezoneInput}
                onChange={(e) => setTimezoneInput(e.target.value)}
                placeholder="America/New_York"
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div className="sm:col-span-2">
              <label
                htmlFor="ob-signoff"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Email Sign-Off
              </label>
              <textarea
                id="ob-signoff"
                rows={2}
                value={signOffInput}
                onChange={(e) => setSignOffInput(e.target.value)}
                placeholder={"Best,\nAlex"}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div className="sm:col-span-2">
              <button
                type="submit"
                disabled={busy}
                className="rounded-xl bg-[#080a0f] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#192232] transition cursor-pointer"
              >
                Save Targeting &amp; Sign-Off
              </button>
            </div>
          </form>
        </section>
      </div>

      {/* Proof Links + Resume PDF Upload */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs space-y-4">
          <h2 className="text-lg font-semibold text-[#0b0b0c] flex items-center gap-2 font-display">
            <LinkIcon className="w-5 h-5 text-[#3064f2]" />
            Proof Links &amp; Highlights ({proofCards.length})
          </h2>
          <form onSubmit={handleIngestLink} className="flex flex-col sm:flex-row gap-2">
            <select
              aria-label="Link label"
              value={linkLabel}
              onChange={(e) => setLinkLabel(e.target.value)}
              className="rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm"
            >
              <option value="github">GitHub</option>
              <option value="portfolio">Portfolio / Site</option>
              <option value="linkedin">LinkedIn / Press</option>
              <option value="docs">Product Docs</option>
            </select>
            <input
              type="url"
              required
              value={linkUrl}
              onChange={(e) => setLinkUrl(e.target.value)}
              placeholder="https://github.com/you/project"
              className="flex-1 rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
            />
            <button
              type="submit"
              disabled={busy}
              className="btn-cobalt rounded-xl px-4 py-2 text-sm font-semibold text-white cursor-pointer"
            >
              Add Link
            </button>
          </form>

          <div className="space-y-2 max-h-64 overflow-y-auto">
            {proofCards.length === 0 ? (
              <p className="text-sm text-[#5c5c66]">
                No Proof Cards added yet. Add your GitHub, portfolio, or product docs URL above.
              </p>
            ) : (
              proofCards.map((card) => (
                <div
                  key={card.proof_id}
                  className="rounded-2xl border border-[#ececec] bg-[#fafaf8] p-3.5 flex items-start justify-between gap-3"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-[#0b0b0c]">{card.headline}</div>
                    <div className="text-xs text-[#5c5c66] mt-0.5">{card.concrete_details}</div>
                    <div className="text-xs text-[#3064f2] mt-1 truncate max-w-md font-mono">
                      {card.source_url}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Delete proof ${card.headline}`}
                    onClick={() => handleDeleteProof(card.proof_id)}
                    className="p-1.5 text-[#8c8c96] hover:text-[#b3261e] disabled:opacity-40 transition cursor-pointer"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              ))
            )}
          </div>
        </section>

        <section className="bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs space-y-4">
          <h2 className="text-lg font-semibold text-[#0b0b0c] flex items-center gap-2 font-display">
            <FileText className="w-5 h-5 text-[#3064f2]" />
            Resume / Product Deck PDF
          </h2>
          <p className="text-sm text-[#5c5c66]">
            Stored privately in your workspace to surface highlights and optionally attach to your
            emails.
          </p>
          <label className="flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-[#dcdad4] bg-[#fafaf8] p-6 cursor-pointer hover:border-[#3064f2] hover:bg-[#3064f2]/[0.03] transition">
            <Upload className="w-6 h-6 text-[#5c5c66] mb-2" />
            <span className="text-sm font-medium text-[#0b0b0c]">
              Upload Resume PDF (max 10 MB)
            </span>
            <input
              type="file"
              accept="application/pdf,.pdf"
              onChange={handleResumeUpload}
              className="hidden"
            />
          </label>
          {overview.resume && (
            <div className="rounded-2xl bg-[#f5f4f1] border border-[#ececec] p-3.5 text-sm">
              <div className="font-semibold text-[#0b0b0c]">{overview.resume.filename}</div>
              <div className="text-xs text-[#5c5c66] tabular-nums mt-0.5">
                {(overview.resume.size_bytes / 1024).toFixed(1)} KB • Uploaded{" "}
                {new Date(overview.resume.uploaded_at).toLocaleDateString()}
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
