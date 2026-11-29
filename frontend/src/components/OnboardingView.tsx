"use client";

import { useEffect, useState } from "react";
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
  const [targetRolesInput, setTargetRolesInput] = useState(
    overview.profile.target_roles.join(", ")
  );
  const [signOffInput, setSignOffInput] = useState(overview.profile.sign_off ?? "");
  const [dailyCapInput, setDailyCapInput] = useState(String(overview.workspace.daily_cap));
  const [timezoneInput, setTimezoneInput] = useState(overview.workspace.timezone);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setTargetRolesInput(overview.profile.target_roles.join(", "));
    setSignOffInput(overview.profile.sign_off ?? "");
    setDailyCapInput(String(overview.workspace.daily_cap));
    setTimezoneInput(overview.workspace.timezone);
  }, [overview]);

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
      await apiClient.updateWorkspace(token, {
        daily_cap: Number(dailyCapInput) || 10,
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
      setErrorMessage(err instanceof ApiError ? err.message : "Could not start Gmail OAuth.");
      setBusy(false);
    }
  }

  async function handleRevokeGmail() {
    setErrorMessage(null);
    setBusy(true);
    try {
      await apiClient.revokeGmail(token);
      setStatusMessage("Gmail OAuth token revoked.");
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Could not revoke Gmail access.");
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
      setStatusMessage(`Link saved (${res.status}): ${res.normalized_url}`);
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to ingest link.");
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
        `Uploaded ${res.resume?.filename ?? file.name} (${res.extracted_chars} chars extracted).`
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
        <div className="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-3 text-sm text-emerald-900">
          {statusMessage}
        </div>
      )}
      {errorMessage && (
        <div role="alert" className="rounded-xl bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-700">
          {errorMessage}
        </div>
      )}

      {/* Workspace Mode Switcher */}
      <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">Workspace Mode</h2>
            <p className="text-sm text-slate-600">
              One dual-mode engine. Switch between founder Job Hunt outreach and B2B Product Marketing.
            </p>
          </div>
          <div className="inline-flex rounded-xl bg-slate-100 p-1" role="group" aria-label="Workspace mode switcher">
            <button
              type="button"
              disabled={busy}
              onClick={() => handleModeSwitch("JOB_HUNT")}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold transition ${
                overview.workspace.mode === "JOB_HUNT"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <Briefcase className="w-4 h-4" />
              Job Hunt
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => handleModeSwitch("PRODUCT_MARKETING")}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold transition ${
                overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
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
        <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-slate-900 flex items-center gap-2">
                <Mail className="w-5 h-5 text-indigo-600" />
                Gmail OAuth Connection
              </h2>
              <p className="text-sm text-slate-600 mt-1">
                Sends directly from your real Gmail with warm-up limits. Encrypted with rotatable Fernet keys.
              </p>
            </div>
            <span
              className={`px-2.5 py-1 rounded-full text-xs font-semibold ${
                overview.gmail.connected
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-amber-100 text-amber-800"
              }`}
            >
              {overview.gmail.connected ? "Connected" : "Not Connected"}
            </span>
          </div>

          {overview.gmail.connected ? (
            <div className="rounded-xl bg-slate-50 border border-slate-200 p-4 text-sm space-y-2">
              <div className="font-medium text-slate-900">
                Account: {overview.gmail.account_email}
              </div>
              <div className="text-xs text-slate-500">
                Scopes: {overview.gmail.scopes.join(", ") || "gmail.send, gmail.readonly"}
              </div>
              <button
                type="button"
                onClick={handleRevokeGmail}
                disabled={busy}
                className="mt-2 px-3 py-1.5 rounded-lg border border-red-200 text-xs font-semibold text-red-700 hover:bg-red-50"
              >
                Disconnect &amp; Revoke Token
              </button>
            </div>
          ) : (
            <div className="space-y-3">
              <label className="flex items-center gap-2 text-sm text-slate-700">
                <input
                  type="checkbox"
                  checked={includeCalendar}
                  onChange={(e) => setIncludeCalendar(e.target.checked)}
                  className="rounded border-slate-300"
                />
                Include read-only Google Calendar slots for 60s Reply Prep Briefs
              </label>
              <button
                type="button"
                onClick={handleConnectGmail}
                disabled={busy}
                className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500"
              >
                <Mail className="w-4 h-4" />
                Connect Gmail Safely
              </button>
            </div>
          )}
        </section>

        <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-semibold text-slate-900">Onboarding Readiness</h2>
            <span className="text-xs font-semibold text-slate-500">
              {overview.onboarding.is_complete
                ? "Ready for Morning Drops"
                : `${overview.onboarding.missing_fields.length} item(s) remaining`}
            </span>
          </div>
          {overview.onboarding.is_complete ? (
            <div className="flex items-center gap-2 text-sm text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-xl p-4">
              <CheckCircle2 className="w-5 h-5 shrink-0" />
              <span>Profile, proof links, and deterministic sign-off are ready.</span>
            </div>
          ) : (
            <div className="rounded-xl bg-slate-50 border border-slate-200 p-4 text-sm text-slate-700 whitespace-pre-line">
              {overview.onboarding.prompt_message}
            </div>
          )}

          <form onSubmit={handleSaveWorkspaceSettings} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="sm:col-span-2">
              <label className="block text-xs font-medium text-slate-600">
                {overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "Target ICP / Buyer Personas (comma-separated)"
                  : "Target Roles (comma-separated)"}
              </label>
              <input
                type="text"
                value={targetRolesInput}
                onChange={(e) => setTargetRolesInput(e.target.value)}
                placeholder="Founding Engineer, Backend Engineer"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-600">Daily Cap</label>
              <input
                type="number"
                min={0}
                max={30}
                value={dailyCapInput}
                onChange={(e) => setDailyCapInput(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-600">Timezone</label>
              <input
                type="text"
                value={timezoneInput}
                onChange={(e) => setTimezoneInput(e.target.value)}
                placeholder="America/New_York"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="block text-xs font-medium text-slate-600">
                Deterministic Sign-Off (appended in Python)
              </label>
              <textarea
                rows={2}
                value={signOffInput}
                onChange={(e) => setSignOffInput(e.target.value)}
                placeholder={"Best,\nAlex"}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div className="sm:col-span-2">
              <button
                type="submit"
                disabled={busy}
                className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800"
              >
                Save Targeting &amp; Sign-Off
              </button>
            </div>
          </form>
        </section>
      </div>

      {/* Proof Links + Resume PDF Upload */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-4">
          <h2 className="text-lg font-semibold text-slate-900 flex items-center gap-2">
            <LinkIcon className="w-5 h-5 text-indigo-600" />
            Proof Links &amp; Atomic Proof Cards ({proofCards.length})
          </h2>
          <form onSubmit={handleIngestLink} className="flex flex-col sm:flex-row gap-2">
            <select
              aria-label="Link label"
              value={linkLabel}
              onChange={(e) => setLinkLabel(e.target.value)}
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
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
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
            >
              Ingest Link
            </button>
          </form>

          <div className="space-y-2 max-h-64 overflow-y-auto">
            {proofCards.length === 0 ? (
              <p className="text-sm text-slate-500">
                No Proof Cards ingested yet. Add your GitHub, portfolio, or product docs URL above.
              </p>
            ) : (
              proofCards.map((card) => (
                <div
                  key={card.proof_id}
                  className="rounded-xl border border-slate-200 p-3 flex items-start justify-between gap-3"
                >
                  <div>
                    <div className="text-sm font-semibold text-slate-900">{card.headline}</div>
                    <div className="text-xs text-slate-600 mt-0.5">{card.concrete_details}</div>
                    <div className="text-xs text-indigo-600 mt-1 truncate max-w-md">
                      {card.source_url}
                    </div>
                  </div>
                  <button
                    type="button"
                    aria-label={`Delete proof ${card.headline}`}
                    onClick={() => handleDeleteProof(card.proof_id)}
                    className="p-1.5 text-slate-400 hover:text-red-600"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              ))
            )}
          </div>
        </section>

        <section className="bg-white rounded-2xl border border-slate-200 p-6 shadow-xs space-y-4">
          <h2 className="text-lg font-semibold text-slate-900 flex items-center gap-2">
            <FileText className="w-5 h-5 text-indigo-600" />
            Resume / Product Deck PDF
          </h2>
          <p className="text-sm text-slate-600">
            Stored tenant-scoped for proof extraction and optional 1-tap Gmail PDF attachment.
          </p>
          <label className="flex flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 p-6 cursor-pointer hover:border-indigo-400 hover:bg-indigo-50/30 transition">
            <Upload className="w-6 h-6 text-slate-500 mb-2" />
            <span className="text-sm font-medium text-slate-700">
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
            <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 text-sm">
              <div className="font-medium text-slate-900">{overview.resume.filename}</div>
              <div className="text-xs text-slate-500">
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
