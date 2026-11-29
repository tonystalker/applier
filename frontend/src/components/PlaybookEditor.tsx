"use client";

import { useState } from "react";
import { Check, Plus, Save } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { EmailTypeConfig } from "@/lib/types";

interface PlaybookEditorProps {
  token: string | null;
  activeSlug: string;
  playbooks: EmailTypeConfig[];
  onRefresh: () => Promise<void>;
}

export function PlaybookEditor({
  token,
  activeSlug,
  playbooks,
  onRefresh,
}: PlaybookEditorProps) {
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
  const [setActiveOnSave, setSetActiveOnSave] = useState(true);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function handleSelect(pb: EmailTypeConfig) {
    setDraft(pb);
    setStatusMessage(null);
    setErrorMessage(null);
  }

  function handleNewPlaybook() {
    setDraft({
      slug: "custom_short_pitch",
      name: "Custom Short Pitch",
      description: "Ultra-concise 4-line founder outreach",
      max_words: 90,
      tone: "direct, peer-to-peer",
      structure: ["micro_audit_hook", "proof_point", "cta"],
      highlight_targets: ["metric", "source_url"],
    });
    setSetActiveOnSave(true);
    setStatusMessage(null);
    setErrorMessage(null);
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    setBusy(true);
    try {
      const normalizedSlug = draft.slug.trim().toLowerCase().replace(/[^a-z0-9_]/g, "_");
      await apiClient.savePlaybook(
        token,
        { ...draft, slug: normalizedSlug },
        setActiveOnSave
      );
      setStatusMessage(`Saved playbook "${draft.name}" (${normalizedSlug}).`);
      await onRefresh();
    } catch (err) {
      setErrorMessage(err instanceof ApiError ? err.message : "Failed to save playbook.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
      <section className="bg-white rounded-2xl border border-slate-200 p-5 shadow-xs space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">Email Playbooks</h2>
          <button
            type="button"
            onClick={handleNewPlaybook}
            className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-600 hover:text-indigo-500"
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
                className={`w-full text-left rounded-xl border p-3 transition ${
                  isSelected
                    ? "border-indigo-500 bg-indigo-50/50"
                    : "border-slate-200 hover:bg-slate-50"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-slate-900">{pb.name}</span>
                  {isActive && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[11px] font-semibold">
                      <Check className="w-3 h-3" /> Active
                    </span>
                  )}
                </div>
                <div className="text-xs text-slate-500 mt-1">
                  {pb.slug} • max {pb.max_words} words
                </div>
              </button>
            );
          })}
        </div>
      </section>

      <section className="lg:col-span-2 bg-white rounded-2xl border border-slate-200 p-6 shadow-xs">
        <h2 className="text-lg font-semibold text-slate-900">Playbook Editor (`email_types`)</h2>
        <p className="text-sm text-slate-600 mt-1">
          Configure word limits, tone, structure, and auto-highlight targets for zero-slop drafts.
        </p>

        {statusMessage && (
          <div className="mt-4 rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2.5 text-sm text-emerald-900">
            {statusMessage}
          </div>
        )}
        {errorMessage && (
          <div role="alert" className="mt-4 rounded-xl bg-red-50 border border-red-200 px-4 py-2.5 text-sm text-red-700">
            {errorMessage}
          </div>
        )}

        <form onSubmit={handleSave} className="mt-5 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label htmlFor="pb-name" className="block text-xs font-medium text-slate-600">
                Playbook Name
              </label>
              <input
                id="pb-name"
                type="text"
                required
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="pb-slug" className="block text-xs font-medium text-slate-600">
                Slug (lowercase_snake_case)
              </label>
              <input
                id="pb-slug"
                type="text"
                required
                value={draft.slug}
                onChange={(e) => setDraft({ ...draft, slug: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono"
              />
            </div>
          </div>

          <div>
            <label htmlFor="pb-desc" className="block text-xs font-medium text-slate-600">
              Description
            </label>
            <input
              id="pb-desc"
              type="text"
              value={draft.description}
              onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label htmlFor="pb-words" className="block text-xs font-medium text-slate-600">
                Max Words (30-500)
              </label>
              <input
                id="pb-words"
                type="number"
                min={30}
                max={500}
                value={draft.max_words}
                onChange={(e) =>
                  setDraft({ ...draft, max_words: Number(e.target.value) || 120 })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="pb-tone" className="block text-xs font-medium text-slate-600">
                Tone
              </label>
              <input
                id="pb-tone"
                type="text"
                value={draft.tone}
                onChange={(e) => setDraft({ ...draft, tone: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div>
            <label htmlFor="pb-structure" className="block text-xs font-medium text-slate-600">
              Structure Steps (comma-separated)
            </label>
            <input
              id="pb-structure"
              type="text"
              value={draft.structure.join(", ")}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  structure: e.target.value
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label htmlFor="pb-highlights" className="block text-xs font-medium text-slate-600">
              Auto-Highlight Targets (comma-separated)
            </label>
            <input
              id="pb-highlights"
              type="text"
              value={draft.highlight_targets.join(", ")}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  highlight_targets: e.target.value
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          <label className="flex items-center gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              checked={setActiveOnSave}
              onChange={(e) => setSetActiveOnSave(e.target.checked)}
              className="rounded border-slate-300"
            />
            Set as active default playbook for Morning Drops
          </label>

          <button
            type="submit"
            disabled={busy}
            className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-800"
          >
            <Save className="w-4 h-4" />
            {busy ? "Saving..." : "Save Playbook"}
          </button>
        </form>
      </section>
    </div>
  );
}
