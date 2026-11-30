"use client";

import { useEffect, useState } from "react";
import { Check, Plus, Save, Trash2 } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { EmailTypeConfig, WorkspaceMode } from "@/lib/types";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { CheckKey } from "./ui/check-key";
import { Input } from "./ui/input";

const SYSTEM_PLAYBOOK_SLUGS = new Set([
  "founder_technical_pitch",
  "short_audit",
  "short_referral",
  "product_beta_invite",
  "b2b_partnership",
]);

const MARKETING_RECOMMENDED_SLUGS = new Set([
  "product_beta_invite",
  "b2b_partnership",
]);

const JOB_RECOMMENDED_SLUGS = new Set([
  "founder_technical_pitch",
  "short_audit",
  "short_referral",
]);

interface PlaybookEditorProps {
  token: string | null;
  activeSlug: string;
  playbooks: EmailTypeConfig[];
  onRefresh: () => Promise<void>;
  workspaceMode?: WorkspaceMode;
}

export function PlaybookEditor({
  token,
  activeSlug,
  playbooks,
  onRefresh,
  workspaceMode = "JOB_HUNT",
}: PlaybookEditorProps) {
  const isMarketing = workspaceMode === "PRODUCT_MARKETING";
  const initial = playbooks.find((p) => p.slug === activeSlug) ?? playbooks[0] ?? {
    slug: "founder_technical_pitch",
    name: "Founder Technical Pitch",
    description: "Problem-first micro-audit hook + concrete proof + soft CTA",
    max_words: 120,
    tone: "direct, technical, concise",
    structure: ["micro_audit_hook", "proof_point", "soft_cta"],
    highlight_targets: ["micro_audit_hook", "concrete_metric"],
  };

  const [draft, setDraft] = useState<EmailTypeConfig>(initial);
  const [maxWordsInput, setMaxWordsInput] = useState<string>(String(initial.max_words));
  const [structureInput, setStructureInput] = useState<string>(initial.structure.join(", "));
  const [highlightsInput, setHighlightsInput] = useState<string>(
    initial.highlight_targets.join(", ")
  );
  const [setActiveOnSave, setSetActiveOnSave] = useState(true);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const matched = playbooks.find((p) => p.slug === draft.slug);
    if (matched) {
      setDraft(matched);
      setMaxWordsInput(String(matched.max_words));
      setStructureInput(matched.structure.join(", "));
      setHighlightsInput(matched.highlight_targets.join(", "));
    } else if (playbooks.length > 0 && draft.slug === activeSlug) {
      const nextActive = playbooks.find((p) => p.slug === activeSlug) ?? playbooks[0];
      setDraft(nextActive);
      setMaxWordsInput(String(nextActive.max_words));
      setStructureInput(nextActive.structure.join(", "));
      setHighlightsInput(nextActive.highlight_targets.join(", "));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbooks, activeSlug]);

  function handleSelect(pb: EmailTypeConfig) {
    setDraft(pb);
    setMaxWordsInput(String(pb.max_words));
    setStructureInput(pb.structure.join(", "));
    setHighlightsInput(pb.highlight_targets.join(", "));
    setStatusMessage(null);
    setErrorMessage(null);
  }

  function handleNewPlaybook() {
    const nextDraft: EmailTypeConfig = {
      slug: "custom_short_pitch",
      name: "Custom Short Pitch",
      description: "Ultra-concise 4-line founder outreach",
      max_words: 90,
      tone: "direct, peer-to-peer",
      structure: ["micro_audit_hook", "proof_point", "cta"],
      highlight_targets: ["metric", "source_url"],
    };
    setDraft(nextDraft);
    setMaxWordsInput(String(nextDraft.max_words));
    setStructureInput(nextDraft.structure.join(", "));
    setHighlightsInput(nextDraft.highlight_targets.join(", "));
    setSetActiveOnSave(true);
    setStatusMessage(null);
    setErrorMessage(null);
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    const normalizedSlug = draft.slug
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_]+/g, "_")
      .replace(/^_+|_+$/g, "");
    if (!normalizedSlug) {
      setErrorMessage("Template ID must contain letters or numbers.");
      return;
    }
    const parsedWords = Number.parseInt(maxWordsInput, 10);
    const clampedWords = Number.isNaN(parsedWords) ? 120 : Math.max(30, Math.min(500, parsedWords));
    const parsedStructure = structureInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const parsedHighlights = highlightsInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    setBusy(true);
    try {
      const payload: EmailTypeConfig = {
        ...draft,
        slug: normalizedSlug,
        max_words: clampedWords,
        structure: parsedStructure,
        highlight_targets: parsedHighlights,
      };
      const res = await apiClient.savePlaybook(token, payload, setActiveOnSave);
      setDraft(res.playbook);
      setMaxWordsInput(String(res.playbook.max_words));
      setStructureInput(res.playbook.structure.join(", "));
      setHighlightsInput(res.playbook.highlight_targets.join(", "));
      setStatusMessage(`Saved playbook "${res.playbook.name}" (${res.playbook.slug}).`);
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to save playbook.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete() {
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      await apiClient.deletePlaybook(token, draft.slug);
      setStatusMessage(`Deleted custom playbook "${draft.slug}".`);
      const fallback = playbooks.find((p) => p.slug !== draft.slug);
      if (fallback) {
        setDraft(fallback);
        setMaxWordsInput(String(fallback.max_words));
        setStructureInput(fallback.structure.join(", "));
        setHighlightsInput(fallback.highlight_targets.join(", "));
      }
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to delete playbook.");
    } finally {
      setBusy(false);
    }
  }

  const isCustomExisting =
    playbooks.some((p) => p.slug === draft.slug) && !SYSTEM_PLAYBOOK_SLUGS.has(draft.slug);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
      <Card className="p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-[var(--ink-primary)] font-display">
            Email Playbooks
          </h2>
          <button
            type="button"
            onClick={handleNewPlaybook}
            className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--cobalt-600)] hover:text-[var(--cobalt-500)] cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" />
            New Playbook
          </button>
        </div>
        <div className="space-y-2">
          {playbooks.map((pb) => {
            const isSelected = pb.slug === draft.slug;
            const isActive = pb.slug === activeSlug;
            return (
              <button
                key={pb.slug}
                type="button"
                onClick={() => handleSelect(pb)}
                className={`w-full text-left rounded-2xl border p-3.5 transition cursor-pointer ${
                  isSelected
                    ? "border-[var(--cobalt-600)] bg-[var(--cobalt-600)]/[0.04]"
                    : "border-[var(--border-subtle)] hover:bg-[var(--surface-input)]"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-[var(--ink-primary)]">{pb.name}</span>
                  <div className="flex items-center gap-1.5">
                    {(isMarketing
                      ? MARKETING_RECOMMENDED_SLUGS.has(pb.slug)
                      : JOB_RECOMMENDED_SLUGS.has(pb.slug)) && (
                      <Badge variant={isMarketing ? "info" : "peach"} className="text-[10px]">
                        {isMarketing ? "GTM" : "Job Hunt"}
                      </Badge>
                    )}
                    {isActive && (
                      <Badge variant="success">
                        <Check className="w-3 h-3" /> Active
                      </Badge>
                    )}
                  </div>
                </div>
                <div className="text-xs text-[var(--ink-secondary)] mt-1 tabular-nums">
                  Max {pb.max_words} words • {pb.tone}
                </div>
              </button>
            );
          })}
        </div>
      </Card>

      <Card className="lg:col-span-2 p-6">
        <h2 className="text-lg font-semibold text-[var(--ink-primary)] font-display">
          Playbook Editor
        </h2>
        <p className="text-sm text-[var(--ink-secondary)] mt-1">
          Configure word limits, tone, structure, and highlight targets for thoughtful outreach.
        </p>

        {statusMessage && (
          <Alert variant="success" className="mt-4 py-2.5">
            {statusMessage}
          </Alert>
        )}
        {errorMessage && (
          <Alert variant="danger" role="alert" className="mt-4 py-2.5">
            {errorMessage}
          </Alert>
        )}

        <form onSubmit={handleSave} className="mt-5 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label
                htmlFor="pb-name"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Playbook Name
              </label>
              <Input
                id="pb-name"
                type="text"
                required
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                className="mt-1.5"
              />
            </div>
            <div>
              <label
                htmlFor="pb-slug"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Template ID (e.g. short_audit)
              </label>
              <Input
                id="pb-slug"
                type="text"
                required
                value={draft.slug}
                onChange={(e) => setDraft({ ...draft, slug: e.target.value })}
                className="mt-1.5 font-mono"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor="pb-desc"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
            >
              Description
            </label>
            <Input
              id="pb-desc"
              type="text"
              value={draft.description}
              onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              className="mt-1.5"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label
                htmlFor="pb-words"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Max Words (30-500)
              </label>
              <Input
                id="pb-words"
                type="number"
                min={30}
                max={500}
                value={maxWordsInput}
                onChange={(e) => setMaxWordsInput(e.target.value)}
                className="mt-1.5 tabular-nums"
              />
            </div>
            <div>
              <label
                htmlFor="pb-tone"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
              >
                Tone
              </label>
              <Input
                id="pb-tone"
                type="text"
                value={draft.tone}
                onChange={(e) => setDraft({ ...draft, tone: e.target.value })}
                className="mt-1.5"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor="pb-structure"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
            >
              Structure Steps (comma-separated)
            </label>
            <Input
              id="pb-structure"
              type="text"
              value={structureInput}
              onChange={(e) => setStructureInput(e.target.value)}
              className="mt-1.5"
            />
          </div>

          <div>
            <label
              htmlFor="pb-highlights"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]"
            >
              Auto-Highlight Targets (comma-separated)
            </label>
            <Input
              id="pb-highlights"
              type="text"
              value={highlightsInput}
              onChange={(e) => setHighlightsInput(e.target.value)}
              className="mt-1.5"
            />
          </div>

          <CheckKey
            checked={setActiveOnSave}
            onCheckedChange={setSetActiveOnSave}
            label="Set as active default playbook for Morning Drops"
            className="text-[var(--ink-primary)]"
          />

          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" disabled={busy}>
              <Save className="w-4 h-4" />
              {busy ? "Saving..." : "Save Playbook"}
            </Button>
            {isCustomExisting && (
              <Button type="button" variant="danger" disabled={busy} onClick={handleDelete}>
                <Trash2 className="w-4 h-4" />
                Delete Playbook
              </Button>
            )}
          </div>
        </form>
      </Card>
    </div>
  );
}
