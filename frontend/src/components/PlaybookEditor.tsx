"use client";

import { useEffect, useState } from "react";
import { Check, Plus, Save, Trash2 } from "lucide-react";
import { apiClient, ApiError } from "@/lib/api";
import type { EmailTypeConfig } from "@/lib/types";

const SYSTEM_PLAYBOOK_SLUGS = new Set([
  "founder_technical_pitch",
  "short_audit",
  "short_referral",
  "product_beta_invite",
  "b2b_partnership",
]);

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
  const [maxWordsInput, setMaxWordsInput] = useState<string>(String(initial.max_words));
  const [setActiveOnSave, setSetActiveOnSave] = useState(true);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const matched = playbooks.find((p) => p.slug === draft.slug);
    if (matched) {
      setDraft(matched);
      setMaxWordsInput(String(matched.max_words));
    } else if (playbooks.length > 0 && draft.slug === activeSlug) {
      const nextActive = playbooks.find((p) => p.slug === activeSlug) ?? playbooks[0];
      setDraft(nextActive);
      setMaxWordsInput(String(nextActive.max_words));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbooks, activeSlug]);

  function handleSelect(pb: EmailTypeConfig) {
    setDraft(pb);
    setMaxWordsInput(String(pb.max_words));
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
      setErrorMessage("Playbook slug must contain letters or numbers.");
      return;
    }
    const parsedWords = Number.parseInt(maxWordsInput, 10);
    const clampedWords = Number.isNaN(parsedWords) ? 120 : Math.max(30, Math.min(500, parsedWords));
    setBusy(true);
    try {
      const payload: EmailTypeConfig = {
        ...draft,
        slug: normalizedSlug,
        max_words: clampedWords,
      };
      const res = await apiClient.savePlaybook(token, payload, setActiveOnSave);
      setDraft(res.playbook);
      setMaxWordsInput(String(res.playbook.max_words));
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
      <section className="bg-white rounded-[20px] border border-[#ececec] p-5 shadow-2xs space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-[#0b0b0c] font-display">Email Playbooks</h2>
          <button
            type="button"
            onClick={handleNewPlaybook}
            className="inline-flex items-center gap-1 text-xs font-semibold text-[#3064f2] hover:text-[#548bff] cursor-pointer"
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
                    ? "border-[#3064f2] bg-[#3064f2]/[0.04]"
                    : "border-[#ececec] hover:bg-[#fafaf8]"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-[#0b0b0c]">{pb.name}</span>
                  {isActive && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] text-[11px] font-semibold">
                      <Check className="w-3 h-3" /> Active
                    </span>
                  )}
                </div>
                <div className="text-xs text-[#5c5c66] mt-1 font-mono tabular-nums">
                  {pb.slug} • max {pb.max_words} words
                </div>
              </button>
            );
          })}
        </div>
      </section>

      <section className="lg:col-span-2 bg-white rounded-[20px] border border-[#ececec] p-6 shadow-2xs">
        <h2 className="text-lg font-semibold text-[#0b0b0c] font-display">
          Playbook Editor (<code className="font-mono text-base">email_types</code>)
        </h2>
        <p className="text-sm text-[#5c5c66] mt-1">
          Configure word limits, tone, structure, and auto-highlight targets for zero-slop drafts.
        </p>

        {statusMessage && (
          <div className="mt-4 rounded-2xl bg-[#e6f4ea] border border-[#137333]/15 px-4 py-2.5 text-sm font-medium text-[#137333]">
            {statusMessage}
          </div>
        )}
        {errorMessage && (
          <div
            role="alert"
            className="mt-4 rounded-2xl bg-[#fdecea] border border-[#b3261e]/15 px-4 py-2.5 text-sm font-medium text-[#b3261e]"
          >
            {errorMessage}
          </div>
        )}

        <form onSubmit={handleSave} className="mt-5 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label
                htmlFor="pb-name"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Playbook Name
              </label>
              <input
                id="pb-name"
                type="text"
                required
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="pb-slug"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Slug (lowercase_snake_case)
              </label>
              <input
                id="pb-slug"
                type="text"
                required
                value={draft.slug}
                onChange={(e) => setDraft({ ...draft, slug: e.target.value })}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm font-mono focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor="pb-desc"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
            >
              Description
            </label>
            <input
              id="pb-desc"
              type="text"
              value={draft.description}
              onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label
                htmlFor="pb-words"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Max Words (30-500)
              </label>
              <input
                id="pb-words"
                type="number"
                min={30}
                max={500}
                value={maxWordsInput}
                onChange={(e) => setMaxWordsInput(e.target.value)}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm tabular-nums focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="pb-tone"
                className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
              >
                Tone
              </label>
              <input
                id="pb-tone"
                type="text"
                value={draft.tone}
                onChange={(e) => setDraft({ ...draft, tone: e.target.value })}
                className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor="pb-structure"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
            >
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
              className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
            />
          </div>

          <div>
            <label
              htmlFor="pb-highlights"
              className="block text-[11px] font-semibold uppercase tracking-[0.06em] text-[#5c5c66]"
            >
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
              className="mt-1.5 w-full rounded-xl border border-[#dcdad4] bg-[#fafaf8] px-3 py-2 text-sm focus:border-[#3064f2] focus:bg-white focus:outline-none"
            />
          </div>

          <label className="flex items-center gap-2 text-sm text-[#0b0b0c]">
            <input
              type="checkbox"
              checked={setActiveOnSave}
              onChange={(e) => setSetActiveOnSave(e.target.checked)}
              className="rounded border-[#dcdad4]"
            />
            Set as active default playbook for Morning Drops
          </label>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={busy}
              className="btn-cobalt inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold text-white cursor-pointer"
            >
              <Save className="w-4 h-4" />
              {busy ? "Saving..." : "Save Playbook"}
            </button>
            {isCustomExisting && (
              <button
                type="button"
                disabled={busy}
                onClick={handleDelete}
                className="inline-flex items-center gap-2 rounded-xl border border-[#b3261e]/25 bg-white px-4 py-2.5 text-sm font-semibold text-[#b3261e] hover:bg-[#fdecea] transition cursor-pointer"
              >
                <Trash2 className="w-4 h-4" />
                Delete Playbook
              </button>
            )}
          </div>
        </form>
      </section>
    </div>
  );
}
