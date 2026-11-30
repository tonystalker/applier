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
import { formatGmailScope, formatOnboardingField } from "@/lib/labels";
import type { DashboardOverview, ProofCard, SeniorityLevel, WorkspaceMode } from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { CheckKey } from "./ui/check-key";
import { ContinuousTabs } from "./ui/continuous-tabs";
import { Input, Select, Textarea } from "./ui/input";
import { ProgressChecklist, type ProgressChecklistItem } from "./ui/progress-checklist";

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
  const locationsKey = overview.profile.preferred_locations.join(", ");
  const yearsExpVal =
    overview.profile.years_of_experience !== null &&
    overview.profile.years_of_experience !== undefined
      ? String(overview.profile.years_of_experience)
      : "";
  const seniorityVal = overview.profile.seniority_level ?? "";
  const valuePropVal = overview.profile.value_proposition ?? "";
  const signOffVal = overview.profile.sign_off ?? "";
  const dailyCapStr = String(overview.workspace.daily_cap);
  const timezoneVal = overview.workspace.timezone;

  const [targetRolesInput, setTargetRolesInput] = useState(targetRolesKey);
  const [locationsInput, setLocationsInput] = useState(locationsKey);
  const [yearsExpInput, setYearsExpInput] = useState(yearsExpVal);
  const [seniorityInput, setSeniorityInput] = useState<string>(seniorityVal);
  const [valuePropInput, setValuePropInput] = useState(valuePropVal);
  const [signOffInput, setSignOffInput] = useState(signOffVal);
  const [dailyCapInput, setDailyCapInput] = useState(dailyCapStr);
  const [timezoneInput, setTimezoneInput] = useState(timezoneVal);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const lastSyncedRef = useRef({
    targetRolesKey,
    locationsKey,
    yearsExpVal,
    seniorityVal,
    valuePropVal,
    signOffVal,
    dailyCapStr,
    timezoneVal,
  });

  useEffect(() => {
    const prev = lastSyncedRef.current;
    if (
      prev.targetRolesKey !== targetRolesKey ||
      prev.locationsKey !== locationsKey ||
      prev.yearsExpVal !== yearsExpVal ||
      prev.seniorityVal !== seniorityVal ||
      prev.valuePropVal !== valuePropVal ||
      prev.signOffVal !== signOffVal ||
      prev.dailyCapStr !== dailyCapStr ||
      prev.timezoneVal !== timezoneVal
    ) {
      setTargetRolesInput(targetRolesKey);
      setLocationsInput(locationsKey);
      setYearsExpInput(yearsExpVal);
      setSeniorityInput(seniorityVal);
      setValuePropInput(valuePropVal);
      setSignOffInput(signOffVal);
      setDailyCapInput(dailyCapStr);
      setTimezoneInput(timezoneVal);
      lastSyncedRef.current = {
        targetRolesKey,
        locationsKey,
        yearsExpVal,
        seniorityVal,
        valuePropVal,
        signOffVal,
        dailyCapStr,
        timezoneVal,
      };
    }
  }, [
    targetRolesKey,
    locationsKey,
    yearsExpVal,
    seniorityVal,
    valuePropVal,
    signOffVal,
    dailyCapStr,
    timezoneVal,
  ]);

  async function handleModeSwitch(mode: WorkspaceMode) {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      await apiClient.updateWorkspace(token, { mode });
      setStatusMessage(
        mode === "JOB_HUNT"
          ? "Switched to Job Hunt Mode: targeting founders & hiring managers."
          : "Switched to Product Marketing Mode: monitoring launch & intent triggers."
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
      const profilePayload: Record<string, unknown> = {
        target_roles: targetRolesInput
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        sign_off: signOffInput.trim(),
      };
      if (locationsInput.trim() || overview.profile.preferred_locations.length > 0) {
        profilePayload.preferred_locations = locationsInput
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
      }
      if (overview.workspace.mode === "JOB_HUNT") {
        const trimmedYears = yearsExpInput.trim();
        if (trimmedYears === "") {
          if (
            overview.profile.years_of_experience !== null &&
            overview.profile.years_of_experience !== undefined
          ) {
            profilePayload.years_of_experience = null;
          }
        } else {
          const parsedYears = Number.parseFloat(trimmedYears);
          if (!Number.isNaN(parsedYears) && parsedYears >= 0 && parsedYears <= 60) {
            profilePayload.years_of_experience = parsedYears;
          }
        }
        if (seniorityInput) {
          profilePayload.seniority_level = seniorityInput as SeniorityLevel;
        } else if (overview.profile.seniority_level) {
          profilePayload.seniority_level = null;
        }
      }
      if (
        overview.workspace.mode === "PRODUCT_MARKETING" &&
        (valuePropInput.trim() || overview.profile.value_proposition)
      ) {
        profilePayload.value_proposition = valuePropInput.trim();
      }
      await apiClient.updateProfile(token, profilePayload);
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
    const raw = linkUrl.trim();
    if (!raw) return;
    const normalizedInput = /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
    setErrorMessage(null);
    setBusy(true);
    try {
      const res = await apiClient.ingestLink(token, normalizedInput, linkLabel);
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

  async function handlePreviewTailoredPdf() {
    setErrorMessage(null);
    setBusy(true);
    try {
      const headers: Record<string, string> = {};
      if (token) headers.Authorization = `Bearer ${token}`;
      const res = await fetch(apiClient.getTailoredResumePreviewUrl("Sample Startup"), {
        headers,
        credentials: "include",
      });
      if (!res.ok) {
        throw new Error("Could not generate tailored resume preview.");
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "tailored_resume_preview.pdf";
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setErrorMessage(
        err instanceof Error ? err.message : "Could not generate tailored resume preview."
      );
    } finally {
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

  const onboardingPrompt =
    overview.onboarding.next_prompt ||
    overview.onboarding.prompt_message ||
    (overview.onboarding.missing_fields.length > 0
      ? `Remaining setup: ${overview.onboarding.missing_fields
          .map((field) => formatOnboardingField(field, overview.workspace.mode))
          .join(", ")}`
      : null);

  const completionPct =
    overview.onboarding.completion_ratio !== undefined
      ? Math.round(overview.onboarding.completion_ratio * 100)
      : overview.onboarding.is_complete
        ? 100
        : Math.max(0, Math.round(((5 - overview.onboarding.missing_fields.length) / 5) * 100));

  const checklistItems: ProgressChecklistItem[] = [
    ...(overview.onboarding.completed_fields ?? []).map((field) => ({
      id: `done-${field}`,
      label: formatOnboardingField(field, overview.workspace.mode),
      done: true,
    })),
    ...overview.onboarding.missing_fields.map((field) => ({
      id: `missing-${field}`,
      label: formatOnboardingField(field, overview.workspace.mode),
      done: false,
    })),
  ];

  const readinessStatusLabel = overview.onboarding.is_complete
    ? "Ready for Morning Drops"
    : `${overview.onboarding.missing_fields.length} item(s) remaining`;

  return (
    <div className="space-y-6">
      {statusMessage && <Alert variant="success">{statusMessage}</Alert>}
      {errorMessage && (
        <Alert variant="danger" role="alert">
          {errorMessage}
        </Alert>
      )}

      {/* Workspace Mode Switcher */}
      <Card
        variant={overview.workspace.mode === "PRODUCT_MARKETING" ? "obsidianElevated" : "light"}
        className="p-6 space-y-4"
      >
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h2
              className={`text-lg font-semibold font-display ${
                overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "text-white"
                  : "text-[var(--ink-primary)]"
              }`}
            >
              Workspace Mode
            </h2>
            <p
              className={`text-sm ${
                overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "text-slate-300"
                  : "text-[var(--ink-secondary)]"
              }`}
            >
              One dual-mode engine. Switch between founder Job Hunt outreach and B2B Product
              Marketing.
            </p>
          </div>
          <ContinuousTabs
            variant="segmented"
            tone={overview.workspace.mode === "PRODUCT_MARKETING" ? "obsidian" : "light"}
            ariaLabel="Workspace mode switcher"
            disabled={busy}
            value={overview.workspace.mode}
            onValueChange={(mode) => void handleModeSwitch(mode)}
            items={[
              {
                id: "JOB_HUNT",
                label: "Job Hunt",
                icon: <Briefcase className="w-4 h-4" />,
              },
              {
                id: "PRODUCT_MARKETING",
                label: "Product Marketing",
                icon: <Rocket className="w-4 h-4" />,
              },
            ]}
          />
        </div>

        <div
          className={`grid grid-cols-1 md:grid-cols-3 gap-3 pt-4 border-t ${
            overview.workspace.mode === "PRODUCT_MARKETING"
              ? "border-white/10"
              : "border-[var(--border-subtle)]"
          }`}
        >
          {(overview.workspace.mode === "PRODUCT_MARKETING"
            ? [
                {
                  title: "Buying-Signal Radar",
                  detail:
                    "Monitors YC batches, Product Hunt launches, new funding rounds, and team hiring triggers.",
                },
                {
                  title: "Decision-Maker Waterfall",
                  detail:
                    "Routes to founders at 1–30 startups, VPs at 31–200, and GTM/Eng leads at 200+ orgs.",
                },
                {
                  title: "Playbook A/B & Follow-Ups",
                  detail:
                    "Tests beta invites vs. partnerships with Day +3/+7/+12 fresh case-study follow-ups.",
                },
              ]
            : [
                {
                  title: "Skip the ATS Black Hole",
                  detail:
                    "Finds freshly funded & hiring teams, then verifies the founder, CTO, or hiring lead with a public source.",
                },
                {
                  title: "Proof-First Cold Intros",
                  detail:
                    "Turns GitHub, portfolio, and resume PDF into concise Proof Cards paired with real product hooks.",
                },
                {
                  title: "5-Sec Chat Approvals",
                  detail:
                    "Morning Drops arrive in iMessage, Slack, or Telegram with 1-tap Send, Edit, Resume toggle, & 60s Reply Prep.",
                },
              ]
          ).map((item) => (
            <div
              key={item.title}
              className={`rounded-2xl p-3.5 text-xs ${
                overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "bg-[var(--obsidian-950)]/80 border border-[var(--obsidian-border)] text-slate-300"
                  : "bg-[var(--surface-stone)] border border-[var(--border-subtle)] text-[var(--ink-secondary)]"
              }`}
            >
              <div
                className={`font-semibold ${
                  overview.workspace.mode === "PRODUCT_MARKETING"
                    ? "text-[var(--cobalt-tint)]"
                    : "text-[var(--ink-primary)]"
                }`}
              >
                {item.title}
              </div>
              <p className="mt-1 leading-relaxed">{item.detail}</p>
            </div>
          ))}
        </div>
      </Card>

      {/* Gmail Connect + Onboarding Readiness */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card className="p-6 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-[var(--ink-primary)] flex items-center gap-2 font-display">
                <Mail className="w-5 h-5 text-[var(--cobalt-600)]" />
                Gmail Connection
              </h2>
              <p className="text-sm text-[var(--ink-secondary)] mt-1">
                Sends directly from your real Gmail with automatic warm-up limits and encrypted
                access.
              </p>
            </div>
            <Badge variant={overview.gmail.connected ? "success" : "warning"}>
              {overview.gmail.connected ? "Connected" : "Not Connected"}
            </Badge>
          </div>

          {overview.gmail.connected ? (
            <div className="rounded-2xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-4 text-sm space-y-2.5">
              <div className="font-semibold text-[var(--ink-primary)]">
                Account: {overview.gmail.account_email}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(overview.gmail.scopes.length > 0
                  ? overview.gmail.scopes.map(formatGmailScope)
                  : ["Send emails", "Read replies"]
                ).map((perm) => (
                  <Badge key={perm} variant="paper">
                    {perm}
                  </Badge>
                ))}
              </div>
              <Button
                type="button"
                variant="danger"
                size="sm"
                onClick={handleRevokeGmail}
                disabled={busy}
                className="mt-1 rounded-xl"
              >
                Disconnect Gmail
              </Button>
            </div>
          ) : (
            <div className="space-y-3">
              <CheckKey
                checked={includeCalendar}
                onCheckedChange={setIncludeCalendar}
                label="Include read-only Google Calendar slots for 60s Reply Prep Briefs"
              />
              <div>
                <Button type="button" onClick={handleConnectGmail} disabled={busy}>
                  <Mail className="w-4 h-4" />
                  Connect Gmail Safely
                </Button>
              </div>
            </div>
          )}
        </Card>

        <Card className="p-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-lg font-semibold text-[var(--ink-primary)] font-display">
              Onboarding Readiness
            </h2>
          </div>

          <ProgressChecklist
            items={checklistItems}
            completionPct={completionPct}
            statusLabel={readinessStatusLabel}
          />

          {overview.onboarding.is_complete ? (
            <Alert variant="success" className="text-sm">
              <span className="inline-flex items-center gap-2">
                <CheckCircle2 className="w-5 h-5 shrink-0" />
                <span>Profile, proof links, and email sign-off are ready.</span>
              </span>
            </Alert>
          ) : (
            onboardingPrompt && (
              <div className="rounded-2xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-4 text-sm text-[var(--ink-primary)] whitespace-pre-line">
                {onboardingPrompt}
              </div>
            )
          )}

          <form onSubmit={handleSaveWorkspaceSettings} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="sm:col-span-2">
              <label
                htmlFor="ob-target-roles"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                {overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "Target Buyer Roles & Personas (comma-separated)"
                  : "Target Roles (comma-separated)"}
              </label>
              <Input
                id="ob-target-roles"
                type="text"
                value={targetRolesInput}
                onChange={(e) => setTargetRolesInput(e.target.value)}
                placeholder={
                  overview.workspace.mode === "PRODUCT_MARKETING"
                    ? "Head of Engineering, VP Product, Founder"
                    : "Founding Engineer, Backend Engineer"
                }
                className="mt-1.5"
              />
            </div>

            <div className="sm:col-span-2">
              <label
                htmlFor="ob-locations"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                {overview.workspace.mode === "PRODUCT_MARKETING"
                  ? "Target Regions (comma-separated)"
                  : "Preferred Locations (comma-separated)"}
              </label>
              <Input
                id="ob-locations"
                type="text"
                value={locationsInput}
                onChange={(e) => setLocationsInput(e.target.value)}
                placeholder="San Francisco, New York, Remote"
                className="mt-1.5"
              />
            </div>

            {overview.workspace.mode === "JOB_HUNT" && (
              <>
                <div>
                  <label
                    htmlFor="ob-years-exp"
                    className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
                  >
                    Years of Experience
                  </label>
                  <Input
                    id="ob-years-exp"
                    type="number"
                    min={0}
                    max={60}
                    step="0.5"
                    value={yearsExpInput}
                    onChange={(e) => setYearsExpInput(e.target.value)}
                    placeholder="2"
                    className="mt-1.5 tabular-nums"
                  />
                </div>
                <div>
                  <label
                    htmlFor="ob-seniority"
                    className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
                  >
                    Seniority Level
                  </label>
                  <Select
                    id="ob-seniority"
                    value={seniorityInput}
                    onChange={(e) => setSeniorityInput(e.target.value)}
                    className="mt-1.5 w-full"
                  >
                    <option value="">Auto / Not set</option>
                    <option value="intern">Intern</option>
                    <option value="new_grad">New Grad</option>
                    <option value="early_career">Early Career (1-2 yrs)</option>
                    <option value="mid">Mid-Level (3-4 yrs)</option>
                    <option value="senior">Senior (5-7 yrs)</option>
                    <option value="staff_plus">Staff+ (8+ yrs)</option>
                  </Select>
                </div>
              </>
            )}

            {overview.workspace.mode === "PRODUCT_MARKETING" && (
              <div className="sm:col-span-2">
                <label
                  htmlFor="ob-value-prop"
                  className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
                >
                  Product Value Proposition
                </label>
                <Input
                  id="ob-value-prop"
                  type="text"
                  value={valuePropInput}
                  onChange={(e) => setValuePropInput(e.target.value)}
                  placeholder="Cut CI flake rate by 48% with zero workflow changes"
                  className="mt-1.5"
                />
              </div>
            )}

            <div>
              <label
                htmlFor="ob-daily-cap"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Daily Send Limit
              </label>
              <Input
                id="ob-daily-cap"
                type="number"
                min={0}
                max={30}
                value={dailyCapInput}
                onChange={(e) => setDailyCapInput(e.target.value)}
                className="mt-1.5 tabular-nums"
              />
            </div>
            <div>
              <label
                htmlFor="ob-timezone"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Timezone
              </label>
              <Input
                id="ob-timezone"
                type="text"
                value={timezoneInput}
                onChange={(e) => setTimezoneInput(e.target.value)}
                placeholder="America/New_York"
                className="mt-1.5"
              />
            </div>
            <div className="sm:col-span-2">
              <label
                htmlFor="ob-signoff"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Email Sign-Off
              </label>
              <Textarea
                id="ob-signoff"
                rows={2}
                value={signOffInput}
                onChange={(e) => setSignOffInput(e.target.value)}
                placeholder={"Best,\nAlex"}
                className="mt-1.5"
              />
            </div>
            <div className="sm:col-span-2">
              <Button type="submit" variant="obsidian" disabled={busy}>
                Save Targeting &amp; Sign-Off
              </Button>
            </div>
          </form>
        </Card>
      </div>

      {/* Proof Links + Resume PDF Upload */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card className="p-6 space-y-4">
          <h2 className="text-lg font-semibold text-[var(--ink-primary)] flex items-center gap-2 font-display">
            <LinkIcon className="w-5 h-5 text-[var(--cobalt-600)]" />
            Proof Links &amp; Highlights ({proofCards.length})
          </h2>
          <form onSubmit={handleIngestLink} className="flex flex-col sm:flex-row gap-2">
            <Select
              aria-label="Link label"
              value={linkLabel}
              onChange={(e) => setLinkLabel(e.target.value)}
            >
              <option value="github">GitHub</option>
              <option value="portfolio">Portfolio / Site</option>
              <option value="linkedin">LinkedIn / Press</option>
              <option value="docs">Product Docs</option>
            </Select>
            <Input
              type="text"
              inputMode="url"
              required
              value={linkUrl}
              onChange={(e) => setLinkUrl(e.target.value)}
              placeholder="https://github.com/you/project"
              className="flex-1"
            />
            <Button type="submit" disabled={busy}>
              Add Link
            </Button>
          </form>

          <div className="space-y-2 max-h-64 overflow-y-auto">
            {proofCards.length === 0 ? (
              <p className="text-sm text-[var(--ink-secondary)]">
                No Proof Cards added yet. Add your GitHub, portfolio, or product docs URL above.
              </p>
            ) : (
              proofCards.map((card) => (
                <div
                  key={card.proof_id}
                  className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-input)] p-3.5 flex items-start justify-between gap-3"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-[var(--ink-primary)]">
                      {card.headline}
                    </div>
                    <div className="text-xs text-[var(--ink-secondary)] mt-0.5">
                      {card.concrete_details}
                    </div>
                    <div className="text-xs text-[var(--cobalt-600)] mt-1 truncate max-w-md font-mono">
                      {card.source_url}
                    </div>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Delete proof ${card.headline}`}
                    onClick={() => handleDeleteProof(card.proof_id)}
                    className="p-1.5 text-[var(--ink-muted)] hover:text-[var(--danger-ink)] disabled:opacity-40 transition cursor-pointer"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              ))
            )}
          </div>
        </Card>

        <Card className="p-6 space-y-4">
          <h2 className="text-lg font-semibold text-[var(--ink-primary)] flex items-center gap-2 font-display">
            <FileText className="w-5 h-5 text-[var(--cobalt-600)]" />
            Resume / Product Deck PDF
          </h2>
          <p className="text-sm text-[var(--ink-secondary)]">
            Stored privately in your workspace to surface highlights and optionally attach to your
            emails.
          </p>
          <label className="flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-[var(--border-strong)] bg-[var(--surface-input)] p-6 cursor-pointer hover:border-[var(--cobalt-600)] hover:bg-[var(--cobalt-600)]/[0.03] transition">
            <Upload className="w-6 h-6 text-[var(--ink-secondary)] mb-2" />
            <span className="text-sm font-medium text-[var(--ink-primary)]">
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
            <div className="rounded-2xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-3.5 text-sm">
              <div className="font-semibold text-[var(--ink-primary)]">
                {overview.resume.filename}
              </div>
              <div className="text-xs text-[var(--ink-secondary)] tabular-nums mt-0.5">
                {(overview.resume.size_bytes / 1024).toFixed(1)} KB • Uploaded{" "}
                {new Date(overview.resume.uploaded_at).toLocaleDateString()}
              </div>
            </div>
          )}
          {(overview.resume || proofCards.length > 0) && overview.workspace.mode === "JOB_HUNT" && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-3.5 text-xs">
              <span className="text-[var(--ink-secondary)]">
                1-page tailored resume automatically reorders highlights per startup.
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={handlePreviewTailoredPdf}
                className="rounded-xl"
              >
                Preview Tailored 1-Page PDF
              </Button>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
