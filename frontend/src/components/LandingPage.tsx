"use client";

import { useState } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  FileText,
  Lock,
  Mail,
  MessageSquare,
  Mic,
  ShieldCheck,
  Sliders,
  Smartphone,
  Sparkles,
  X,
} from "lucide-react";
import type { VerifyAuthResponse, WorkspaceMode } from "@/lib/types";
import { AuthGate } from "./AuthGate";

interface LandingPageProps {
  onAuthenticated: (auth: VerifyAuthResponse) => void;
  loadError?: string | null;
  onRetrySession?: () => void;
  onClearSession?: () => void;
}

type TimelineKey = "immediately" | "five_min" | "week_one";

const TIMELINE_SCENES: Record<
  TimelineKey,
  {
    badge: string;
    title: string;
    needsYou: number;
    subtitle: string;
    items: { label: string; detail: string; status: string; tone: "lavender" | "gold" | "green" }[];
  }
> = {
  immediately: {
    badge: "Immediately",
    title: "Distill your links & resume into verified Proof Cards",
    needsYou: 0,
    subtitle:
      "Drop your GitHub, portfolio, or product docs. We turn your real work into concise Proof Cards with verifiable source links.",
    items: [
      {
        label: "github.com/alex/bitcask-go",
        detail: "100k ops/sec Go storage engine • 412 stars • v1.4 release",
        status: "2 Proof Cards",
        tone: "green",
      },
      {
        label: "alexrivera.dev/raft-notes",
        detail: "Distributed consensus benchmark + failure-recovery trace",
        status: "Verified URL",
        tone: "lavender",
      },
      {
        label: "Alex_Rivera_CV.pdf",
        detail: "4,180 chars indexed • Attached only when you toggle Resume ON",
        status: "Encrypted",
        tone: "gold",
      },
    ],
  },
  five_min: {
    badge: "About 5 minutes",
    title: "Morning Drop arrives in iMessage, Slack, or Telegram",
    needsYou: 3,
    subtitle:
      "Only verified contacts with a public source link make the cut. Zero guessed addresses. Nothing leaves your Gmail until you tap Approve.",
    items: [
      {
        label: "Acme AI (YC W25) — Jane Founder",
        detail: "Source: yc.com/companies/acme-ai • Micro-audit: v0.9 query latency",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Vektor Labs — CTO",
        detail: "Source: vektorlabs.dev/about • 14-day outreach check: 1/3 slots",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Natural Send Pacing",
        detail: "4–12 min spaced delivery • Warm-up Day 2 cap: 3/day",
        status: "Armed",
        tone: "lavender",
      },
    ],
  },
  week_one: {
    badge: "Week 1 onward",
    title: "Smart reply detection & Playbook performance",
    needsYou: 1,
    subtitle:
      "Automatic detection for founder replies, your manual Gmail replies, out-of-office return dates, and bounces with automatic co-founder recovery.",
    items: [
      {
        label: "Founder Technical Pitch",
        detail: "18 sent • 7 founder replies • Auto-highlighted micro-audit hook",
        status: "38.9% reply",
        tone: "green",
      },
      {
        label: "Short Audit",
        detail: "17 sent • 5 founder replies • Day +3/+7/+12 fresh-proof follow-ups",
        status: "29.4% reply",
        tone: "lavender",
      },
      {
        label: "OOO & Bounce Recovery",
        detail: "1 thread paused until Dec 4 • 1 bounce routed to verified co-founder",
        status: "Auto-handled",
        tone: "gold",
      },
    ],
  },
};

const FAQ_ITEMS = [
  {
    q: "Does Outreach Copilot ever send an email without my approval?",
    a: "Never by default. Every cold email pauses and waits for your explicit 1-tap approval (or quick voice edit) in iMessage, Slack, or Telegram. Follow-ups also wait for your approval unless you turn on auto-send.",
  },
  {
    q: "Why does Gmail only request send and read-only permissions?",
    a: "We follow strict minimal-permission principles so your inbox stays yours. Your access token is encrypted at rest with automatic key rotation, Calendar availability is strictly optional for Reply Prep Briefs, and you can disconnect in one click.",
  },
  {
    q: "What is the 14-day founder anti-saturation cap?",
    a: "When multiple members match the same freshly funded startup, we cap outreach to at most 3 high-fit candidates per founder every 14 days and route additional matches to another verified co-founder. That prevents inbox fatigue and protects everyone's deliverability.",
  },
  {
    q: "How does iMessage / RCS linking work in seconds?",
    a: "You generate a 6-character code in your workspace and text it once to our dedicated number. Your phone links immediately—so you can drop voice notes, links, and resume PDFs right from Messages.",
  },
  {
    q: "Can one account run both Job Hunt and Product Marketing?",
    a: "Yes. Switch workspace mode anytime between Job Hunt (targeting founders, CTOs, and hiring managers) and Product Marketing (monitoring launch, funding, and buyer intent signals) inside the same account.",
  },
  {
    q: "How do Day +3, +7, and +12 follow-ups avoid repeating the same pitch?",
    a: "Each conversation tracks which highlights you have already shared. Follow-ups automatically pick an unused Proof Card and reply inline inside your original Gmail thread—stopping the instant you or the founder replies.",
  },
];

export function LandingPage({
  onAuthenticated,
  loadError,
  onRetrySession,
  onClearSession,
}: LandingPageProps) {
  const [previewMode, setPreviewMode] = useState<WorkspaceMode>("JOB_HUNT");
  const [activeScene, setActiveScene] = useState<TimelineKey>("five_min");

  function focusSignIn() {
    const el = document.getElementById("auth-email") as HTMLInputElement | null;
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      setTimeout(() => el.focus(), 250);
    }
  }

  const scene = TIMELINE_SCENES[activeScene];

  return (
    <div className="min-h-screen bg-white text-[#0b0b0c] overflow-x-hidden">
      {loadError && (
        <div
          role="alert"
          className="bg-[#feefc3] border-b border-[#8a5300]/20 px-4 py-2.5 text-center text-xs font-medium text-[#8a5300] flex flex-wrap items-center justify-center gap-3"
        >
          <span>{loadError}</span>
          {onRetrySession && (
            <button
              type="button"
              onClick={onRetrySession}
              className="px-2.5 py-1 rounded-lg bg-[#080a0f] text-white font-semibold hover:bg-[#192232] transition cursor-pointer"
            >
              Retry Workspace
            </button>
          )}
          {onClearSession && (
            <button
              type="button"
              onClick={onClearSession}
              className="px-2.5 py-1 rounded-lg border border-[#8a5300]/30 bg-white text-[#8a5300] font-semibold hover:bg-[#fafaf8] transition cursor-pointer"
            >
              Sign out
            </button>
          )}
        </div>
      )}

      {/* Editorial Sticky Navbar */}
      <header className="sticky top-0 z-40 bg-white/85 backdrop-blur-xl border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <a href="#hero" className="flex items-center gap-2.5 group shrink-0">
            <span className="h-8 w-8 rounded-xl bg-[#080a0f] text-white inline-flex items-center justify-center shadow-xs group-hover:scale-[1.03] transition-transform">
              <ShieldCheck className="w-4 h-4 text-[#b8c5ff]" />
            </span>
            <span className="font-semibold tracking-tight text-sm sm:text-base text-[#0b0b0c]">
              Outreach Copilot
            </span>
          </a>

          <nav className="hidden lg:flex items-center gap-7 text-xs font-medium text-[#5c5c66]">
            <a href="#problem-solution" className="hover:text-[#0b0b0c] transition">
              Why Direct
            </a>
            <a href="#how-it-works" className="hover:text-[#0b0b0c] transition">
              How it works
            </a>
            <a href="#zero-slop" className="hover:text-[#0b0b0c] transition">
              Draft Quality
            </a>
            <a href="#channels" className="hover:text-[#0b0b0c] transition">
              Channels
            </a>
            <a href="#pricing" className="hover:text-[#0b0b0c] transition">
              Pricing
            </a>
            <a href="#faq" className="hover:text-[#0b0b0c] transition">
              FAQ
            </a>
          </nav>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={focusSignIn}
              className="hidden sm:inline-flex px-3.5 py-2 rounded-xl text-xs font-semibold text-[#5c5c66] hover:text-[#0b0b0c] hover:bg-[#f5f4f1] transition cursor-pointer"
            >
              Sign in
            </button>
            <button
              type="button"
              onClick={focusSignIn}
              className="btn-cobalt inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold text-white cursor-pointer"
            >
              <span>Get started</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </header>

      {/* Hero Section — Editorial Architectural Canvas */}
      <section
        id="hero"
        className="relative overflow-hidden hero-grid-bg bg-gradient-to-b from-white via-white to-[#f5f4f1] pt-12 sm:pt-20 pb-16 sm:pb-24 border-b border-[#ececec]"
      >
        <div className="max-w-5xl mx-auto px-4 sm:px-6">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-8">
            <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full bg-[#e6f4ea] border border-[#137333]/15 text-[#137333] text-[11px] sm:text-xs font-semibold shadow-2xs">
              <span className="h-2 w-2 rounded-full bg-[#137333] animate-pulse shrink-0" />
              <span>Morning Drops live • Zero blind sends</span>
            </div>

            {/* Dual-Mode Preview Switcher */}
            <div
              className="inline-flex rounded-full bg-[#f5f4f1] border border-[#e3e1dc] p-1 shadow-2xs"
              role="group"
              aria-label="Preview workspace mode"
            >
              <button
                type="button"
                onClick={() => setPreviewMode("JOB_HUNT")}
                className={`px-3.5 py-1.5 rounded-full text-xs font-semibold transition cursor-pointer ${
                  previewMode === "JOB_HUNT"
                    ? "bg-[#080a0f] text-white shadow-xs"
                    : "text-[#5c5c66] hover:text-[#0b0b0c]"
                }`}
              >
                Job Hunt
              </button>
              <button
                type="button"
                onClick={() => setPreviewMode("PRODUCT_MARKETING")}
                className={`px-3.5 py-1.5 rounded-full text-xs font-semibold transition cursor-pointer ${
                  previewMode === "PRODUCT_MARKETING"
                    ? "bg-[#080a0f] text-white shadow-xs"
                    : "text-[#5c5c66] hover:text-[#0b0b0c]"
                }`}
              >
                Product Marketing
              </button>
            </div>
          </div>

          <h1 className="font-editorial text-[38px] sm:text-6xl lg:text-[68px] leading-[1.03] text-[#0b0b0c] max-w-4xl">
            {previewMode === "JOB_HUNT" ? (
              <>
                Skip the ATS queue. Text your copilot,{" "}
                <span className="relative inline-block">
                  <span className="relative z-10">email the founder.</span>
                  <span
                    aria-hidden="true"
                    className="absolute left-0 right-0 bottom-1 sm:bottom-1.5 h-3 sm:h-3.5 bg-[#ffd0c4] -z-0 rounded-sm"
                  />
                </span>
              </>
            ) : (
              <>
                Skip the spray-and-pray blaster.{" "}
                <span className="relative inline-block">
                  <span className="relative z-10">Close from your real Gmail.</span>
                  <span
                    aria-hidden="true"
                    className="absolute left-0 right-0 bottom-1 sm:bottom-1.5 h-3 sm:h-3.5 bg-[#ffd0c4] -z-0 rounded-sm"
                  />
                </span>
              </>
            )}
          </h1>

          <p className="mt-6 text-base sm:text-xl text-[#5c5c66] max-w-2xl leading-relaxed font-normal">
            {previewMode === "JOB_HUNT"
              ? "A voice-first outreach copilot that turns your GitHub, portfolio, and resume into verified founder emails—approved by you in 5 seconds over iMessage, Slack, or Telegram."
              : "Spot launch, YC, and funding triggers, match verified buyer contacts with public sources, and send thoughtful B2B outreach from your real Gmail with 1-tap approval."}
          </p>

          {/* Hero Single-Input Pill Auth Capture */}
          <div className="mt-9">
            <AuthGate variant="hero" onAuthenticated={onAuthenticated} />
          </div>

          {/* Metrics Proof Strip */}
          <div className="mt-12 grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
            <div className="card-lift rounded-2xl bg-white border border-[#ececec] p-4 sm:p-5 shadow-2xs">
              <div className="text-xl sm:text-3xl font-bold tracking-tight text-[#0b0b0c] tabular-nums">
                {previewMode === "JOB_HUNT" ? "34.8%" : "31.4%"}
              </div>
              <div className="text-xs font-medium text-[#5c5c66] mt-1.5 leading-snug">
                {previewMode === "JOB_HUNT"
                  ? "Founder reply rate vs 1.4% ATS forms"
                  : "Signal-triggered reply vs 1.2% blasts"}
              </div>
            </div>
            <div className="card-lift rounded-2xl bg-white border border-[#ececec] p-4 sm:p-5 shadow-2xs">
              <div className="text-xl sm:text-3xl font-bold tracking-tight text-[#0b0b0c] tabular-nums">
                4–12 min
              </div>
              <div className="text-xs font-medium text-[#5c5c66] mt-1.5 leading-snug">
                Natural send pacing + inbox warm-up
              </div>
            </div>
            <div className="card-lift rounded-2xl bg-white border border-[#ececec] p-4 sm:p-5 shadow-2xs">
              <div className="text-xl sm:text-3xl font-bold tracking-tight text-[#0b0b0c] tabular-nums">
                3 max
              </div>
              <div className="text-xs font-medium text-[#5c5c66] mt-1.5 leading-snug">
                Senders per founder every 14 days
              </div>
            </div>
            <div className="card-lift rounded-2xl bg-white border border-[#ececec] p-4 sm:p-5 shadow-2xs">
              <div className="text-xl sm:text-3xl font-bold tracking-tight text-[#137333] tabular-nums">
                0 blind sends
              </div>
              <div className="text-xs font-medium text-[#5c5c66] mt-1.5 leading-snug">
                Explicit human approval before dispatch
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Problem vs. Solution — Warm Stone Band */}
      <section id="problem-solution" className="bg-[#f5f4f1] py-16 sm:py-24 border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <span className="inline-flex items-center px-3 py-1 rounded-full bg-white border border-[#ececec] text-[11px] font-semibold uppercase tracking-[0.08em] text-[#5c5c66]">
              The Problem vs. Direct Proof
            </span>
            <h2 className="font-editorial text-3xl sm:text-5xl text-[#0b0b0c] mt-3 leading-[1.06]">
              {previewMode === "JOB_HUNT"
                ? "Cold forms auto-reject. Verified proof lands in the founder's primary inbox."
                : "Burner blasts hit spam. Signal-driven proof lands in the buyer's primary inbox."}
            </h2>
          </div>

          <div className="mt-10 grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left: ATS Auto-rejected / Blast table */}
            <div className="card-lift bg-white rounded-[22px] border border-[#ececec] p-6 sm:p-7 shadow-xs flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[#ececec]">
                  <div>
                    <div className="text-sm font-semibold text-[#0b0b0c]">
                      {previewMode === "JOB_HUNT"
                        ? "Traditional ATS & Blast Sequencers"
                        : "Spray-and-Pray Outbound Sequencers"}
                    </div>
                    <div className="text-xs text-[#5c5c66] mt-0.5">
                      {previewMode === "JOB_HUNT"
                        ? "600+ applicants per posting • automated keyword filters"
                        : "Shared burner domains • unverified scraped lists"}
                    </div>
                  </div>
                  <span className="shrink-0 px-2.5 py-1 rounded-full bg-[#fdecea] text-[#b3261e] text-xs font-semibold">
                    {previewMode === "JOB_HUNT" ? "1.4% reply rate" : "1.2% reply rate"}
                  </span>
                </div>

                <div className="mt-4 divide-y divide-[#ececec] text-sm">
                  {(previewMode === "JOB_HUNT"
                    ? [
                        {
                          company: "Stripe",
                          role: "Backend Engineer",
                          status: "Auto-rejected (42s)",
                          tone: "red",
                        },
                        {
                          company: "Linear",
                          role: "Product Engineer",
                          status: "No response • 640 queued",
                          tone: "amber",
                        },
                        {
                          company: "Vercel",
                          role: "GTM Engineer",
                          status: "ATS keyword mismatch",
                          tone: "red",
                        },
                        {
                          company: "Cursor",
                          role: "Founding Systems",
                          status: "Stalled in recruiter triage",
                          tone: "amber",
                        },
                      ]
                    : [
                        {
                          company: "Series A SaaS List",
                          role: "2,400 scraped contacts",
                          status: "14% hard bounce rate",
                          tone: "red",
                        },
                        {
                          company: "Burner Domain #3",
                          role: "300 blasts/day",
                          status: "Landed in Promotions",
                          tone: "amber",
                        },
                        {
                          company: "Generic AI Opener",
                          role: "Template personalization",
                          status: "Flagged as template spam",
                          tone: "red",
                        },
                        {
                          company: "Rigid Sequence",
                          role: "Missed OOO return",
                          status: "Follow-up fired blindly",
                          tone: "amber",
                        },
                      ]
                  ).map((row) => (
                    <div key={row.company} className="py-3.5 flex items-center justify-between gap-3">
                      <div>
                        <div className="font-semibold text-[#0b0b0c]">{row.company}</div>
                        <div className="text-xs text-[#5c5c66]">{row.role}</div>
                      </div>
                      <span
                        className={`shrink-0 px-2.5 py-1 rounded-full text-xs font-semibold ${
                          row.tone === "red"
                            ? "bg-[#fdecea] text-[#b3261e]"
                            : "bg-[#feefc3] text-[#8a5300]"
                        }`}
                      >
                        {row.status}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="mt-5 pt-4 border-t border-[#ececec] text-xs text-[#5c5c66] flex items-center gap-2">
                <X className="w-4 h-4 text-[#b3261e] shrink-0" />
                <span>
                  Buried beside generic blasts or filtered before a decision-maker ever sees your work.
                </span>
              </div>
            </div>

            {/* Right: Founder / Buyer Direct Gmail Thread */}
            <div className="card-lift bg-white rounded-[22px] border border-[#dcdad4] p-6 sm:p-7 shadow-sm flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[#ececec]">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="h-9 w-9 rounded-full bg-[#080a0f] text-white text-xs font-bold flex items-center justify-center shrink-0">
                      {previewMode === "JOB_HUNT" ? "JF" : "MK"}
                    </span>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-[#0b0b0c] truncate">
                        {previewMode === "JOB_HUNT"
                          ? "Re: Go KV storage + Acme v0.9"
                          : "Re: Cut CI flake rate 48% after your launch"}
                      </div>
                      <div className="text-xs text-[#5c5c66] truncate">
                        {previewMode === "JOB_HUNT"
                          ? "Jane Founder <jane@acme.ai> • Verified via yc.com"
                          : "Maya Kim <maya@northstar.dev> • Verified via Changelog"}
                      </div>
                    </div>
                  </div>
                  <span className="shrink-0 px-2.5 py-1 rounded-full bg-[#e6f4ea] text-[#137333] text-xs font-semibold">
                    Replied in 3h
                  </span>
                </div>

                {/* Sent Message */}
                <div className="mt-4 rounded-2xl bg-[#f5f4f1] border border-[#ececec] p-4 text-xs sm:text-sm text-[#0b0b0c] space-y-2.5 leading-relaxed">
                  <div className="flex flex-wrap items-center gap-2 text-[11px] font-medium text-[#5c5c66]">
                    <span className="px-2.5 py-0.5 rounded-full bg-white border border-[#ececec]">
                      {previewMode === "JOB_HUNT"
                        ? "Founder Technical Pitch"
                        : "Product Beta Invite"}
                    </span>
                    <span className="px-2.5 py-0.5 rounded-full bg-white border border-[#ececec]">
                      98 words • Verified proof
                    </span>
                  </div>
                  {previewMode === "JOB_HUNT" ? (
                    <>
                      <p>
                        Jane — saw your{" "}
                        <span className="bg-[#ffd0c4]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                          v0.9 write-ahead log latency note
                        </span>{" "}
                        on the Acme changelog.
                      </p>
                      <p>
                        I just shipped a{" "}
                        <span className="bg-[#ffd0c4]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                          Bitcask Go KV engine hitting 100k ops/sec
                        </span>{" "}
                        (<span className="underline text-[#3064f2]">github.com/alex/bitcask-go</span>)
                        with zero-copy compaction. Worth sending a 2-minute benchmark diff?
                      </p>
                    </>
                  ) : (
                    <>
                      <p>
                        Maya — congrats on the{" "}
                        <span className="bg-[#ffd0c4]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                          Northstar v2 SDK launch
                        </span>{" "}
                        on Product Hunt yesterday.
                      </p>
                      <p>
                        We helped{" "}
                        <span className="bg-[#ffd0c4]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                          Vektor cut flaky CI reruns by 48%
                        </span>{" "}
                        (<span className="underline text-[#3064f2]">tracepilot.dev/case/vektor</span>
                        ). Want a 90-second sandbox run against your public SDK repo?
                      </p>
                    </>
                  )}
                  <p className="text-[#5c5c66]">Best, Alex</p>
                </div>

                {/* Founder / Buyer Reply */}
                <div className="mt-3 rounded-2xl bg-[#e6f4ea]/65 border border-[#137333]/20 p-4 text-xs sm:text-sm text-[#0b0b0c]">
                  <div className="flex items-center justify-between text-[11px] font-semibold text-[#137333] mb-1">
                    <span>
                      {previewMode === "JOB_HUNT"
                        ? "Jane Founder • Primary Inbox"
                        : "Maya Kim • Primary Inbox"}
                    </span>
                    <span>Today, 11:18 AM</span>
                  </div>
                  <p>
                    {previewMode === "JOB_HUNT"
                      ? "“Hey Alex — actually read your Bitcask compaction README this morning. Free Thursday at 2pm PT for a quick technical chat?”"
                      : "“Hey Alex — CI flake rate jumped right after launch. Happy to test a sandbox run on Thursday afternoon if you send the link.”"}
                  </p>
                </div>
              </div>

              <div className="mt-5 pt-4 border-t border-[#ececec] text-xs text-[#137333] font-medium flex items-center gap-2">
                <Check className="w-4 h-4 shrink-0" />
                <span>
                  60-second Reply Prep Brief + 2 calendar-aware reply drafts pushed to your phone.
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 4-Step Daily Loop Workflow Cards */}
      <section className="bg-white py-16 sm:py-24 border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <span className="inline-flex items-center px-3 py-1 rounded-full bg-[#f5f4f1] border border-[#ececec] text-[11px] font-semibold uppercase tracking-[0.08em] text-[#5c5c66]">
              Voice-First Daily Loop
            </span>
            <h2 className="font-editorial text-3xl sm:text-5xl text-[#0b0b0c] mt-3 leading-[1.06]">
              Four texts a day. The same sharp copilot across iMessage, Slack, &amp; Telegram.
            </h2>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5">
            {/* Step 1 */}
            <div className="card-lift rounded-[22px] bg-[#f5f4f1] border border-[#ececec] p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[#5c5c66]">
                  STEP 01
                </div>
                <h3 className="text-base font-semibold text-[#0b0b0c] mt-1">
                  Drop links or a voice memo
                </h3>
                <div className="mt-4 space-y-2.5">
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2.5 text-xs shadow-xs">
                    <div className="flex items-center gap-2 font-medium">
                      <FileText className="w-3.5 h-3.5 shrink-0" />
                      <span>Alex_Rivera_CV.pdf</span>
                    </div>
                    <div className="text-[10px] text-white/80 mt-0.5">240 KB • PDF Attachment</div>
                  </div>
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2.5 text-xs shadow-xs">
                    <div className="flex items-center gap-2">
                      <Mic className="w-3.5 h-3.5 shrink-0" />
                      <div className="flex items-center gap-0.5 flex-1" aria-hidden="true">
                        {[4, 8, 12, 7, 14, 9, 5, 11, 13, 6, 9, 4].map((h, i) => (
                          <span
                            key={i}
                            style={{ height: `${h}px` }}
                            className="w-1 rounded-full bg-white/85"
                          />
                        ))}
                      </div>
                      <span className="font-mono text-[10px] tabular-nums">0:14</span>
                    </div>
                    <div className="text-[11px] text-white/95 mt-1.5">
                      &ldquo;Target seed AI infra, keep emails under 4 lines.&rdquo;
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[#5c5c66] mt-5 leading-relaxed">
                Rapid bursts merge into one thought, and voice memos transcribe automatically.
              </p>
            </div>

            {/* Step 2 */}
            <div className="card-lift rounded-[22px] bg-[#f5f4f1] border border-[#ececec] p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[#5c5c66]">
                  STEP 02
                </div>
                <h3 className="text-base font-semibold text-[#0b0b0c] mt-1">
                  8:00 AM Morning Drop
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="mr-auto max-w-[95%] bg-[#e9e9eb] text-[#0b0b0c] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs">
                    <div className="font-semibold">Acme AI (YC W25) • 94% match</div>
                    <div className="text-[11px] text-[#5c5c66] mt-0.5">
                      Contact: Jane Founder (yc.com/companies/acme-ai)
                    </div>
                    <div className="mt-2 bg-white rounded-xl p-2 text-[11px] border border-black/5 leading-snug">
                      &ldquo;Saw your v0.9 WAL latency note — built a Go KV hitting 100k ops/s...&rdquo;
                    </div>
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      <span className="px-2 py-0.5 rounded-md bg-[#137333] text-white text-[10px] font-semibold">
                        Approve
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-white text-[#0b0b0c] text-[10px] font-semibold border border-black/10">
                        Edit
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-white text-[#5c5c66] text-[10px] font-semibold border border-black/10">
                        Skip
                      </span>
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[#5c5c66] mt-5 leading-relaxed">
                Verified contacts only. Zero guessed addresses; public source URL on every lead.
              </p>
            </div>

            {/* Step 3 */}
            <div className="card-lift rounded-[22px] bg-[#f5f4f1] border border-[#ececec] p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[#5c5c66]">
                  STEP 03
                </div>
                <h3 className="text-base font-semibold text-[#0b0b0c] mt-1">
                  1-tap edit or global rule
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2 text-xs shadow-xs">
                    &ldquo;Always mention my zero-copy compaction benchmark, never say quick chat.&rdquo;
                  </div>
                  <div className="mr-auto max-w-[95%] bg-[#e9e9eb] text-[#0b0b0c] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs">
                    <div className="font-semibold text-[#137333]">
                      Preference updated: Writing style
                    </div>
                    <div className="text-[11px] text-[#5c5c66] mt-1">
                      Draft refreshed in place &amp; queued with natural send spacing.
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[#5c5c66] mt-5 leading-relaxed">
                Preferences update cleanly in place — no stale prompt bloat or contradictions.
              </p>
            </div>

            {/* Step 4 */}
            <div className="card-lift rounded-[22px] bg-[#f5f4f1] border border-[#ececec] p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[#5c5c66]">
                  STEP 04
                </div>
                <h3 className="text-base font-semibold text-[#0b0b0c] mt-1">
                  60-sec Reply Prep Brief
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="mr-auto max-w-[95%] bg-[#e9e9eb] text-[#0b0b0c] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs space-y-1.5">
                    <div className="font-semibold text-[#3064f2]">
                      Founder Reply Detected — Acme AI
                    </div>
                    <div className="text-[11px] text-[#0b0b0c]">
                      • $4.2M seed • 11 engineers • Hiring systems lead
                    </div>
                    <div className="text-[11px] text-[#5c5c66]">
                      • 3 likely technical questions + Thu 2:00 PM PT open slot
                    </div>
                    <div className="pt-1 flex gap-1.5">
                      <span className="px-2 py-0.5 rounded-md bg-[#3064f2] text-white text-[10px] font-semibold">
                        Send Draft #1
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-white text-[#0b0b0c] text-[10px] font-semibold border border-black/10">
                        Draft #2
                      </span>
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[#5c5c66] mt-5 leading-relaxed">
                Follow-ups cancel automatically the instant you or the founder replies.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* Obsidian Dark Live Product Story Scenes */}
      <section id="how-it-works" className="bg-[#080a0f] text-white py-20 sm:py-24 border-b border-white/10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-6">
            <div className="max-w-2xl">
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-[#192232] border border-[#344054] text-[#b8c5ff] text-xs font-semibold">
                <Sparkles className="w-3.5 h-3.5" />
                Live Product Timeline
              </span>
              <h2 className="font-editorial text-3xl sm:text-5xl text-white mt-3 leading-[1.06]">
                Watch one workspace go from raw links to founder replies.
              </h2>
            </div>

            {/* Interactive Timeline Pills */}
            <div
              className="inline-flex flex-wrap gap-1.5 rounded-2xl bg-[#121519] border border-[#344054] p-1.5 self-start"
              role="tablist"
              aria-label="Product timeline scenes"
            >
              {(["immediately", "five_min", "week_one"] as TimelineKey[]).map((key) => (
                <button
                  key={key}
                  id={`timeline-tab-${key}`}
                  type="button"
                  role="tab"
                  aria-selected={activeScene === key}
                  aria-controls="timeline-panel"
                  onClick={() => setActiveScene(key)}
                  className={`px-3.5 py-2 rounded-xl text-xs font-semibold transition cursor-pointer ${
                    activeScene === key
                      ? "btn-cobalt text-white"
                      : "text-slate-300 hover:text-white hover:bg-white/5"
                  }`}
                >
                  {TIMELINE_SCENES[key].badge}
                </button>
              ))}
            </div>
          </div>

          <div
            id="timeline-panel"
            role="tabpanel"
            aria-labelledby={`timeline-tab-${activeScene}`}
            className="mt-10 obsidian-card-elevated p-6 sm:p-8 shadow-2xl"
          >
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-6 border-b border-white/10">
              <div>
                <div className="text-xs font-mono uppercase tracking-wider text-[#b8c5ff]">
                  {scene.badge}
                </div>
                <h3 className="text-xl sm:text-2xl font-semibold text-white mt-1 font-display">
                  {scene.title}
                </h3>
                <p className="text-sm text-slate-300 mt-1.5 max-w-2xl leading-relaxed">
                  {scene.subtitle}
                </p>
              </div>
              <div className="shrink-0 inline-flex items-center gap-2.5 px-4 py-2.5 rounded-2xl bg-[#080a0f] border border-[#344054] self-start sm:self-auto">
                <span className="text-xs text-slate-400">Needs you</span>
                <span
                  className={`text-lg font-bold tabular-nums px-2.5 py-0.5 rounded-lg ${
                    scene.needsYou > 0
                      ? "bg-[#f5c46b]/15 text-[#f5c46b] border border-[#f5c46b]/30"
                      : "bg-[#e6f4ea]/15 text-emerald-300 border border-emerald-400/20"
                  }`}
                >
                  {scene.needsYou}
                </span>
              </div>
            </div>

            <div className="mt-6 grid grid-cols-1 md:grid-cols-3 gap-4">
              {scene.items.map((item) => (
                <div
                  key={item.label}
                  className="rounded-2xl bg-[#080a0f]/80 border border-[#344054] p-4 sm:p-5 flex flex-col justify-between gap-3 hover:border-[#5b7cff]/50 transition"
                >
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div className="text-sm font-semibold text-white break-words">
                        {item.label}
                      </div>
                      <span
                        className={`shrink-0 px-2.5 py-0.5 rounded-full text-[11px] font-semibold tabular-nums ${
                          item.tone === "gold"
                            ? "bg-[#f5c46b]/15 text-[#f5c46b] border border-[#f5c46b]/30"
                            : item.tone === "green"
                              ? "bg-emerald-500/15 text-emerald-300 border border-emerald-400/25"
                              : "bg-[#b8c5ff]/15 text-[#b8c5ff] border border-[#b8c5ff]/30"
                        }`}
                      >
                        {item.status}
                      </span>
                    </div>
                    <p className="text-xs text-slate-400 mt-2.5 leading-relaxed">{item.detail}</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>

      {/* Dark Contrast "Humanized emails. Not AI slop." Gmail Compose Critique */}
      <section id="zero-slop" className="bg-[#0b0b0c] text-[#f5f5f7] py-20 sm:py-24 border-b border-white/10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <span className="inline-flex items-center px-3 py-1 rounded-full bg-white/5 border border-white/15 text-[11px] font-semibold uppercase tracking-[0.08em] text-[#ffd0c4]">
              Crafted Outreach Engine
            </span>
            <h2 className="font-editorial text-3xl sm:text-5xl text-white mt-3 leading-[1.06]">
              Humanized emails. Not AI slop.
            </h2>
            <p className="mt-3 text-sm sm:text-base text-slate-300 leading-relaxed">
              Every draft opens with a real observation from the startup&apos;s homepage,
              changelog, or repo, pairs it with up to 2 concrete Proof Cards, strips generic fluff,
              and signs off cleanly in your exact voice.
            </p>
          </div>

          <div className="mt-10 grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Critique Mockup */}
            <div className="obsidian-card p-6 space-y-4">
              <div className="flex items-center justify-between border-b border-white/10 pb-3">
                <div className="text-xs font-mono text-slate-400">
                  TYPICAL AI COLD EMAIL (BLOCKED)
                </div>
                <span className="px-2.5 py-0.5 rounded-full bg-[#fdecea] text-[#b3261e] text-[11px] font-semibold">
                  3 clichés flagged
                </span>
              </div>
              <div className="space-y-3.5 text-sm leading-relaxed text-slate-300">
                <p>
                  <span className="line-through text-red-400/90">
                    I hope this email finds you well!
                  </span>{" "}
                  <span className="inline-block px-2 py-0.5 rounded bg-[#feefc3] text-[#8a5300] text-[11px] font-semibold align-middle">
                    Banned cliché
                  </span>
                </p>
                <p>
                  <span className="line-through text-red-400/90">
                    I&apos;m reaching out because I&apos;m passionate about leveraging cutting-edge
                    synergies at your innovative company.
                  </span>{" "}
                  <span className="inline-block px-2 py-0.5 rounded bg-[#feefc3] text-[#8a5300] text-[11px] font-semibold align-middle">
                    No real proof
                  </span>
                </p>
                <p>
                  <span className="line-through text-red-400/90">
                    Let me know if you&apos;d like to hop on a quick 15-minute call to explore
                    potential synergies!
                  </span>{" "}
                  <span className="inline-block px-2 py-0.5 rounded bg-[#feefc3] text-[#8a5300] text-[11px] font-semibold align-middle">
                    High-friction CTA
                  </span>
                </p>
              </div>
            </div>

            {/* Rewritten Gmail Window */}
            <div className="obsidian-card-elevated p-6 space-y-4 border-[#5b7cff]/40">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-3">
                <div>
                  <div className="text-xs font-mono text-[#b8c5ff]">
                    OUTREACH COPILOT • PERSONAL GMAIL DRAFT
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">
                    To: jane@acme.ai • Subj: Go KV storage + Acme v0.9
                  </div>
                </div>
                <span className="px-2.5 py-0.5 rounded-full bg-[#e6f4ea] text-[#137333] text-[11px] font-semibold">
                  Verified • 98 words
                </span>
              </div>

              <div className="space-y-3 text-sm leading-relaxed text-slate-100">
                <p>
                  Jane — noticed in your{" "}
                  <span className="bg-[#ffd0c4]/20 text-[#ffd0c4] px-1.5 py-0.5 rounded box-decoration-clone">
                    v0.9 changelog
                  </span>{" "}
                  that write-ahead log sync is still single-threaded on cold restarts.
                </p>
                <p>
                  I built a{" "}
                  <span className="bg-[#b8c5ff]/20 text-[#b8c5ff] px-1.5 py-0.5 rounded box-decoration-clone">
                    Bitcask-style Go KV engine (100k ops/sec, github.com/alex/bitcask-go)
                  </span>{" "}
                  that cut recovery p99 by 63% using segmented hints.
                </p>
                <p>Want me to send over the 15-line recovery benchmark?</p>
                <p className="text-slate-400 pt-1">
                  Best,
                  <br />
                  Alex
                </p>
              </div>
            </div>
          </div>

          {/* 3 Gmail Safety Promises */}
          <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <Mail className="w-5 h-5 text-[#b8c5ff]" />
              <h3 className="text-sm font-semibold text-white mt-3">Minimal Gmail Permissions</h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Requests only send and read-only access (plus optional Calendar availability). Never
                asks for inbox deletion or Drive access.
              </p>
            </div>
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <Lock className="w-5 h-5 text-[#b8c5ff]" />
              <h3 className="text-sm font-semibold text-white mt-3">
                Encrypted Token Storage
              </h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Access tokens are encrypted at rest with automatic key rotation and 1-click instant
                disconnect from your dashboard.
              </p>
            </div>
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <ShieldCheck className="w-5 h-5 text-[#f5c46b]" />
              <h3 className="text-sm font-semibold text-white mt-3">
                14-Day Warm-Up &amp; Spam Protection
              </h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Day 1–3 starts at 3 sends/day with natural 4–12 min spacing, while global bounce
                blocking and founder caps protect your domain.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* 3-Column Comparison Table */}
      <section className="bg-[#080a0f] text-white py-20 sm:py-24 border-b border-white/10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <h2 className="font-editorial text-3xl sm:text-5xl text-white leading-[1.06]">
              Why builders switch from spreadsheets &amp; spam blasters.
            </h2>
          </div>

          <div className="mt-10 overflow-x-auto rounded-2xl">
            <table className="w-full min-w-[680px] border-separate border-spacing-0 text-sm">
              <thead>
                <tr className="text-left">
                  <th className="py-4 pr-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Capability
                  </th>
                  <th className="py-4 px-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Manual Cold Email
                  </th>
                  <th className="py-4 px-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Generic AI Sequencers
                  </th>
                  <th className="py-4 pl-4 pr-4 text-xs font-semibold uppercase tracking-wider text-[#f5c46b] bg-[#192232] rounded-t-2xl border-t border-x border-b border-b-white/10 border-[#344054]">
                    Outreach Copilot
                  </th>
                </tr>
              </thead>
              <tbody>
                {[
                  [
                    "Sending identity",
                    "Real Gmail (manual)",
                    "Burner domains / shared IPs",
                    "Your real Gmail + natural pacing",
                  ],
                  [
                    "Contact verification",
                    "Manual guessing",
                    "Unverified scrapes / bounces",
                    "Verified sources + bounce blocking",
                  ],
                  [
                    "Founder spam protection",
                    "None",
                    "Thundering-herd blasts",
                    "14-day max 3 senders / founder cap",
                  ],
                  [
                    "Approval & edits",
                    "Copy-paste tabs",
                    "Auto-sends blindly",
                    "5-sec approval via iMessage, Slack, or Telegram",
                  ],
                  [
                    "Reply handling",
                    "Forgotten threads",
                    "Dumb follow-ups keep firing",
                    "Smart reply detection + 60s Prep Brief",
                  ],
                ].map(([cap, manual, blaster, copilot], idx, arr) => {
                  const isLast = idx === arr.length - 1;
                  const rowBorder = isLast ? "" : "border-b border-white/10";
                  return (
                    <tr key={cap}>
                      <td className={`py-4 pr-4 font-medium text-slate-200 ${rowBorder}`}>{cap}</td>
                      <td className={`py-4 px-4 text-slate-400 ${rowBorder}`}>{manual}</td>
                      <td className={`py-4 px-4 text-slate-400 ${rowBorder}`}>{blaster}</td>
                      <td
                        className={`py-4 px-4 font-medium text-white bg-[#192232] border-x border-[#344054] ${
                          isLast ? "rounded-b-2xl border-b" : "border-b border-b-white/10"
                        }`}
                      >
                        <span className="inline-flex items-center gap-1.5">
                          <Check className="w-4 h-4 text-[#b8c5ff] shrink-0" />
                          <span>{copilot}</span>
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {/* Channels & Ecosystem Strip */}
      <section id="channels" className="bg-[#f5f4f1] py-16 sm:py-20 border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
            <div>
              <span className="inline-flex items-center px-3 py-1 rounded-full bg-white border border-[#ececec] text-[11px] font-semibold uppercase tracking-[0.08em] text-[#5c5c66]">
                Your Daily Surface
              </span>
              <h2 className="font-editorial text-3xl sm:text-4xl text-[#0b0b0c] mt-2">
                Pick your daily copilot channel.
              </h2>
            </div>
            <p className="text-xs sm:text-sm text-[#5c5c66] max-w-md">
              Switch apps anytime inside your dashboard without losing your writing preferences,
              Proof Cards, or outreach history.
            </p>
          </div>

          <div className="mt-8 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            {[
              {
                icon: Smartphone,
                title: "iMessage / RCS",
                badge: "Instant Link",
                desc: "Link your phone in seconds with a 6-digit code. Send voice memos & resumes right from Messages.",
              },
              {
                icon: MessageSquare,
                title: "Slack Copilot",
                badge: "One-Click Install",
                desc: "Interactive approval cards, instant in-thread edits, and $0 extra messaging fees.",
              },
              {
                icon: Sliders,
                title: "Telegram Bot",
                badge: "Global • Voice Notes",
                desc: "Fast voice-note transcription and one-tap inline approval buttons worldwide.",
              },
              {
                icon: Mail,
                title: "Gmail + Calendar",
                badge: "Security Audited",
                desc: "Authentic plain-text sending, reply threading, and optional Calendar availability.",
              },
            ].map((ch) => {
              const Icon = ch.icon;
              return (
                <div
                  key={ch.title}
                  className="card-lift bg-white rounded-[22px] border border-[#ececec] p-5 shadow-2xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <Icon className="w-5 h-5 text-[#3064f2]" />
                    <span className="px-2.5 py-0.5 rounded-full bg-[#f5f4f1] text-[11px] font-semibold text-[#5c5c66]">
                      {ch.badge}
                    </span>
                  </div>
                  <h3 className="text-base font-semibold text-[#0b0b0c] mt-3.5">{ch.title}</h3>
                  <p className="text-xs text-[#5c5c66] mt-1.5 leading-relaxed">{ch.desc}</p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* Pricing Split */}
      <section id="pricing" className="bg-white py-20 sm:py-24 border-b border-[#ececec]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
            <div className="max-w-2xl">
              <span className="inline-flex items-center px-3 py-1 rounded-full bg-[#f5f4f1] border border-[#ececec] text-[11px] font-semibold uppercase tracking-[0.08em] text-[#5c5c66]">
                Simple, Transparent Pricing
              </span>
              <h2 className="font-editorial text-3xl sm:text-5xl text-[#0b0b0c] mt-3 leading-[1.06]">
                Start free to inspect drafts. Upgrade when you ship.
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
              <span className="px-3 py-1 rounded-full bg-[#f5f4f1] border border-[#ececec] text-[#5c5c66]">
                Run it yourself: Free &amp; Weekly Sprint
              </span>
              <span className="px-3 py-1 rounded-full bg-[#080a0f] border border-[#344054] text-[#f5c46b]">
                Pro &amp; Growth: Full Copilot Suite
              </span>
            </div>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5">
            {/* FREE */}
            <div className="card-lift rounded-[22px] bg-[#f5f4f1] border border-[#ececec] p-6 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-[#0b0b0c]">Free</div>
                  <span className="shrink-0 whitespace-nowrap px-2.5 py-0.5 rounded-full bg-white border border-[#ececec] text-[11px] font-semibold text-[#5c5c66]">
                    Starter
                  </span>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-[#0b0b0c] tabular-nums">$0</span>
                  <span className="text-xs text-[#5c5c66]">/ forever</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[#5c5c66]">
                  0 Gmail sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-[#5c5c66]">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#137333] shrink-0 mt-0.5" />
                    <span>Daily matched startups &amp; verified founder names</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#137333] shrink-0 mt-0.5" />
                    <span>1 copy-paste personalized draft/day</span>
                  </li>
                </ul>
              </div>
              <button
                type="button"
                onClick={focusSignIn}
                className="mt-6 w-full rounded-xl border border-[#dcdad4] bg-white px-4 py-2.5 text-xs font-semibold text-[#0b0b0c] hover:bg-[#fafaf8] transition cursor-pointer"
              >
                Start Free
              </button>
            </div>

            {/* WEEKLY_SPRINT */}
            <div className="card-lift rounded-[22px] bg-white border border-[#ececec] p-6 shadow-2xs flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-[#0b0b0c]">Weekly Sprint</div>
                  <span className="shrink-0 whitespace-nowrap px-2.5 py-0.5 rounded-full bg-[#f5f4f1] border border-[#ececec] text-[11px] font-semibold text-[#5c5c66]">
                    Self-Serve
                  </span>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-[#0b0b0c] tabular-nums">$7</span>
                  <span className="text-xs text-[#5c5c66]">/ week</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[#3064f2]">
                  10 sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-[#5c5c66]">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#137333] shrink-0 mt-0.5" />
                    <span>10 founder emails/day via your real Gmail</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#137333] shrink-0 mt-0.5" />
                    <span>Automated follow-ups &amp; voice note edits</span>
                  </li>
                </ul>
              </div>
              <button
                type="button"
                onClick={focusSignIn}
                className="mt-6 w-full rounded-xl bg-[#080a0f] px-4 py-2.5 text-xs font-semibold text-white hover:bg-[#192232] transition cursor-pointer"
              >
                Start Weekly Sprint
              </button>
            </div>

            {/* JOB_PRO (Featured Obsidian Cobalt) */}
            <div className="card-lift obsidian-card-elevated p-6 flex flex-col justify-between text-white border-[#5b7cff]/60 ring-1 ring-[#5b7cff]/30 shadow-xl">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-white">Job Seeker Pro</div>
                  <span className="shrink-0 whitespace-nowrap px-2.5 py-0.5 rounded-full bg-[#f5c46b]/15 text-[#f5c46b] border border-[#f5c46b]/30 text-[11px] font-semibold">
                    Most Popular
                  </span>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$19</span>
                  <span className="text-xs text-slate-400">/ month</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[#b8c5ff]">
                  15 sends/day • 2 workspaces
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#b8c5ff] shrink-0 mt-0.5" />
                    <span>iMessage + Slack + Telegram copilot</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[#b8c5ff] shrink-0 mt-0.5" />
                    <span>Custom playbooks + 60s Reply Prep Briefs</span>
                  </li>
                </ul>
              </div>
              <button
                type="button"
                onClick={focusSignIn}
                className="mt-6 w-full btn-cobalt rounded-xl px-4 py-2.5 text-xs font-semibold text-white cursor-pointer"
              >
                Choose Job Seeker Pro
              </button>
            </div>

            {/* GROWTH */}
            <div className="card-lift obsidian-card p-6 flex flex-col justify-between text-white">
              <div>
                <div className="flex items-start justify-between gap-2">
                  <div className="text-sm font-semibold text-white">Growth / Outbound</div>
                  <span className="shrink-0 whitespace-nowrap px-2 py-0.5 rounded-full bg-[#b8c5ff]/15 text-[#b8c5ff] text-[11px] font-semibold">
                    GTM Teams
                  </span>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$39</span>
                  <span className="text-xs text-slate-400">/ month</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[#b8c5ff]">
                  30 sends/day • 5 workspaces
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Playbook A/B reply rate analytics</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Job Hunt + Product Marketing workspaces</span>
                  </li>
                </ul>
              </div>
              <button
                type="button"
                onClick={focusSignIn}
                className="mt-6 w-full rounded-xl border border-[#344054] bg-white/5 px-4 py-2.5 text-xs font-semibold text-white hover:bg-white/10 transition cursor-pointer"
              >
                Choose Growth
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* FAQ <details> Accordion */}
      <section id="faq" className="bg-[#f5f4f1] py-16 sm:py-24 border-b border-[#ececec]">
        <div className="max-w-4xl mx-auto px-4 sm:px-6">
          <h2 className="font-editorial text-3xl sm:text-5xl text-[#0b0b0c] text-center">
            Frequently asked questions
          </h2>
          <div className="mt-10 space-y-3">
            {FAQ_ITEMS.map((item) => (
              <details
                key={item.q}
                className="editorial-faq group bg-white rounded-2xl border border-[#ececec] px-5 py-4 shadow-2xs"
              >
                <summary className="flex items-center justify-between gap-4 cursor-pointer text-sm sm:text-base font-semibold text-[#0b0b0c]">
                  <span>{item.q}</span>
                  <ChevronDown className="w-4 h-4 text-[#5c5c66] shrink-0 transition-transform group-open:rotate-180" />
                </summary>
                <p className="mt-3 text-sm text-[#5c5c66] leading-relaxed">{item.a}</p>
              </details>
            ))}
          </div>
        </div>
      </section>

      {/* Dark Editorial Footer */}
      <footer className="bg-[#080a0f] text-slate-300 py-14">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 flex flex-col md:flex-row md:items-center md:justify-between gap-8">
          <div className="max-w-md">
            <div className="flex items-center gap-2.5">
              <span className="h-8 w-8 rounded-xl bg-[#192232] border border-[#344054] inline-flex items-center justify-center">
                <ShieldCheck className="w-4 h-4 text-[#b8c5ff]" />
              </span>
              <span className="font-semibold text-white">Outreach Copilot</span>
            </div>
            <p className="mt-3 text-xs text-slate-400 leading-relaxed">
              Voice-first outreach for Job Hunt &amp; Product Marketing. Private workspace isolation,
              encrypted Gmail access, and human approval before every send.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-5 text-xs">
            <a href="#problem-solution" className="hover:text-white transition">
              Why Direct
            </a>
            <a href="#how-it-works" className="hover:text-white transition">
              Timeline
            </a>
            <a href="#zero-slop" className="hover:text-white transition">
              Draft Quality
            </a>
            <a href="#pricing" className="hover:text-white transition">
              Pricing
            </a>
            <button
              type="button"
              onClick={focusSignIn}
              className="btn-cobalt inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold text-white cursor-pointer"
            >
              <span>Get Started Free</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
        <div className="max-w-6xl mx-auto px-4 sm:px-6 mt-10 pt-6 border-t border-white/10 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[11px] text-slate-500">
          <span>Outreach Copilot — Human-approved outreach from your own Gmail</span>
          <span>Private workspaces • Minimal permissions • 1-click disconnect</span>
        </div>
      </footer>
    </div>
  );
}
