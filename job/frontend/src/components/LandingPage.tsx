"use client";

import { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  Clock,
  Copy,
  ExternalLink,
  FileText,
  Lock,
  LockOpen,
  Mail,
  Menu,
  MessageSquare,
  Paperclip,
  ShieldCheck,
  Sliders,
  Smartphone,
  Sparkles,
  X,
} from "lucide-react";
import { apiClient } from "@/lib/api";
import type { PublicDigestResponse, VerifyAuthResponse } from "@/lib/types";
import { AuthGate } from "./AuthGate";
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from "./ui/accordion";
import { Alert } from "./ui/alert";
import { AnimatedGroup } from "./ui/animated-group";
import { AnimatedNumber } from "./ui/animated-number";
import { Badge } from "./ui/badge";
import { BorderTrail } from "./ui/border-trail";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { InView } from "./ui/in-view";
import { Spotlight } from "./ui/spotlight";
import { StatusIndicator } from "./ui/status-indicator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs";
import { ThinkingPill } from "./ui/thinking-pill";
import { VoiceMemoCard } from "./ui/voice-memo-card";

interface LandingPageProps {
  onAuthenticated: (auth: VerifyAuthResponse) => void;
  loadError?: string | null;
  onRetrySession?: () => void;
  onClearSession?: () => void;
  referralCode?: string | null;
}

type TimelineKey = "immediately" | "five_min" | "week_one";

interface SceneItem {
  label: string;
  detail: string;
  status: string;
  tone: "lavender" | "gold" | "green";
}

interface TimelineScene {
  badge: string;
  title: string;
  needsYou: number;
  subtitle: string;
  items: SceneItem[];
}

const TIMELINE_SCENES: Record<TimelineKey, TimelineScene> = {
  immediately: {
    badge: "Immediately",
    title: "Distill your links & resume into verified Proof Cards",
    needsYou: 0,
    subtitle:
      "Drop your GitHub, portfolio, or case studies. We turn your real work into concise Proof Cards with verifiable source links.",
    items: [
      {
        label: "github.com/alex/fast-store",
        detail: "100k ops/sec open-source storage engine • 412 stars • v1.4 release",
        status: "2 Proof Cards",
        tone: "green",
      },
      {
        label: "alexrivera.dev/scaling-notes",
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
        label: "Acme AI (YC W25) • Jane Founder",
        detail: "Source: yc.com/companies/acme-ai • Observation: v0.9 release latency note",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Vektor Labs • CTO",
        detail: "Source: vektorlabs.dev/about • 14-day outreach check: 1/3 slots",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Natural Send Pacing",
        detail: "4-12 min spaced delivery • Warm-up Day 2 cap: 3/day",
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
        detail: "18 sent • 7 founder replies • Auto-highlighted observation hook",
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

interface ShowcaseThreadMessage {
  id: string;
  kind: "sent" | "queued" | "reply";
  stepLabel: string;
  timingLabel: string;
  playbook?: string;
  subject: string;
  senderOrRecipient: string;
  hasResumeAttachment?: boolean;
  body: string;
  proofPoints?: string[];
}

interface ShowcaseSampleRow {
  company: string;
  domain: string;
  signal: string;
  contact: string;
  email: string;
  emailSource: string;
  subject: string;
  sentAgo: string;
  status: string;
  fup: string;
  fupVariant: "warning" | "success" | "neutral" | "darkGold" | "darkSuccess" | "darkLavender";
  matchScore: number;
  matchReason: string;
  messages: ShowcaseThreadMessage[];
}

const SHOWCASE_ROWS: ShowcaseSampleRow[] = [
  {
    company: "Acme AI",
    domain: "acme.ai",
    signal: "YC W25",
    contact: "Jane Founder • CEO",
    email: "jane@acme.ai",
    emailSource: "yc.com/companies/acme-ai",
    subject: "Open-source storage engine + Acme v0.9",
    sentAgo: "Sent 3 days ago",
    status: "Active",
    fup: "Follow-up due now",
    fupVariant: "warning",
    matchScore: 94,
    matchReason:
      "YC W25 infrastructure startup noting single-threaded cold-restart recovery in its v0.9 changelog.",
    messages: [
      {
        id: "acme-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 3 days ago",
        playbook: "Founder Technical Pitch",
        subject: "Open-source storage engine + Acme v0.9",
        senderOrRecipient: "To: jane@acme.ai",
        hasResumeAttachment: true,
        body:
          "Jane, I noticed in your v0.9 changelog that cold-restart recovery still runs single-threaded.\n\n" +
          "I built an open-source storage engine hitting 100k ops/sec (github.com/alex/fast-store) that cut recovery latency by 63% using segmented hints.\n\n" +
          "Want me to send over the 15-line recovery benchmark?\n\nBest,\nAlex",
        proofPoints: ["github.com/alex/fast-store", "63% recovery speedup"],
      },
      {
        id: "acme-step-1",
        kind: "queued",
        stepLabel: "Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)",
        timingLabel: "Due now • Fresh unused Proof Card",
        playbook: "Founder Technical Pitch",
        subject: "Re: Open-source storage engine + Acme v0.9",
        senderOrRecipient: "To: jane@acme.ai (in-thread reply)",
        body:
          "Jane, quick follow-up with a different angle: I also documented our crash-recovery consensus trace (alexrivera.dev/scaling-notes) showing zero dropped writes across 500 simulated restarts.\n\n" +
          "Happy to share the benchmark script if it helps as you scale v0.9.\n\nBest,\nAlex",
        proofPoints: ["alexrivera.dev/scaling-notes"],
      },
    ],
  },
  {
    company: "Vektor Labs",
    domain: "vektorlabs.dev",
    signal: "$4.2M Seed",
    contact: "Sam Chen • CTO",
    email: "sam@vektorlabs.dev",
    emailSource: "vektorlabs.dev/about",
    subject: "Zero-copy compaction benchmark",
    sentAgo: "Sent 1 day ago",
    status: "Replied",
    fup: "Replied (stopped)",
    fupVariant: "success",
    matchScore: 92,
    matchReason:
      "Freshly funded seed engineering team hiring distributed storage builders with Go/Rust compaction experience.",
    messages: [
      {
        id: "vektor-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 1 day ago",
        playbook: "Short Audit",
        subject: "Zero-copy compaction benchmark",
        senderOrRecipient: "To: sam@vektorlabs.dev",
        body:
          "Sam, congrats on Vektor's $4.2M seed and the write-path architecture post.\n\n" +
          "I wrote up a zero-copy compaction benchmark (alexrivera.dev/scaling-notes) that dropped p99 write stalls by 44% under sustained ingestion.\n\n" +
          "Open to a 10-minute systems note swap this week?\n\nBest,\nAlex",
        proofPoints: ["alexrivera.dev/scaling-notes", "44% p99 stall drop"],
      },
      {
        id: "vektor-reply-1",
        kind: "reply",
        stepLabel: "Founder Reply Detected • Follow-Ups Halted",
        timingLabel: "Replied 18 hours ago • 60s Prep Brief sent",
        subject: "Re: Zero-copy compaction benchmark",
        senderOrRecipient: "From: Sam Chen <sam@vektorlabs.dev>",
        body:
          "Hey Alex, actually read your compaction README this morning. Free Thursday at 2pm PT for a quick technical chat?",
      },
    ],
  },
  {
    company: "PulseGrid",
    domain: "pulsegrid.dev",
    signal: "Hiring Systems",
    contact: "Aria Patel • Co-Founder",
    email: "aria@pulsegrid.dev",
    emailSource: "pulsegrid.dev/team",
    subject: "Cut tail latency 63% in Go WAL",
    sentAgo: "Sent 2 days ago",
    status: "Active",
    fup: "Due tomorrow (Step 1/3)",
    fupVariant: "neutral",
    matchScore: 89,
    matchReason:
      "PulseGrid engineering careers page highlights Go WAL durability and tail-latency telemetry.",
    messages: [
      {
        id: "pulse-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 2 days ago",
        playbook: "Founder Technical Pitch",
        subject: "Cut tail latency 63% in Go WAL",
        senderOrRecipient: "To: aria@pulsegrid.dev",
        hasResumeAttachment: true,
        body:
          "Aria, saw PulseGrid is hiring systems engineers to harden your Go WAL pipeline.\n\n" +
          "In my open-source storage engine (github.com/alex/fast-store, 412 stars), batched fsync groups cut tail latency by 63% without sacrificing durability.\n\n" +
          "Would it be useful to send a 2-minute trace breakdown?\n\nBest,\nAlex",
        proofPoints: ["github.com/alex/fast-store"],
      },
      {
        id: "pulse-step-1",
        kind: "queued",
        stepLabel: "Follow-Up #1 (Day +3 • Scheduled Tomorrow)",
        timingLabel: "Scheduled in 24h • Auto-cancels on reply",
        playbook: "Founder Technical Pitch",
        subject: "Re: Cut tail latency 63% in Go WAL",
        senderOrRecipient: "To: aria@pulsegrid.dev (in-thread reply)",
        body:
          "Aria, one quick addition: here's the failure-recovery chaos suite we used to verify zero data loss under abrupt node kills (alexrivera.dev/scaling-notes).\n\n" +
          "Happy to walk through the Go WAL diffs if helpful.\n\nBest,\nAlex",
        proofPoints: ["alexrivera.dev/scaling-notes"],
      },
    ],
  },
];

const FAQ_ITEMS = [
  {
    q: "Does Job Outreach Copilot ever send an email without my approval?",
    a: "Never by default. Every cold email pauses and waits for your explicit 1-tap approval (or quick voice edit) in iMessage, Slack, or Telegram. Follow-ups also wait for your approval unless you turn on auto-send.",
  },
  {
    q: "Why does Gmail only request send and read-only permissions?",
    a: "We follow strict minimal-permission principles so your inbox stays yours. Your access is encrypted at rest with automatic rotation, Calendar availability is strictly optional for Reply Prep Briefs, and you can disconnect in one click.",
  },
  {
    q: "What is the 14-day founder anti-saturation cap?",
    a: "When multiple candidates match the same freshly funded startup, we cap outreach to at most 3 high-fit senders per founder every 14 days and route additional matches to another verified co-founder. That prevents inbox fatigue and protects everyone's deliverability.",
  },
  {
    q: "How does iMessage / RCS linking work in seconds?",
    a: "You generate a 6-character code in your workspace and text it once to our dedicated number. Your phone links immediately, so you can drop voice notes, links, and resume PDFs right from Messages.",
  },
  {
    q: "How does the 1-page tailored PDF resume attachment work?",
    a: "When you upload your resume PDF and add GitHub or portfolio Proof Cards, we automatically rank and reorder your strongest highlights for each target startup while keeping your resume to one crisp page. You can toggle Resume attachment ON or OFF before approving any email.",
  },
  {
    q: "How do Day +3, +7, and +12 follow-ups avoid repeating the same pitch?",
    a: "Each conversation tracks which highlights you have already shared. Follow-ups automatically pick an unused Proof Card and reply inline inside your original Gmail thread, stopping the instant you or the founder replies.",
  },
];

export function LandingPage({
  onAuthenticated,
  loadError,
  onRetrySession,
  onClearSession,
  referralCode = null,
}: LandingPageProps) {
  const [activeScene, setActiveScene] = useState<TimelineKey>("five_min");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [selectedShowcaseRow, setSelectedShowcaseRow] = useState<ShowcaseSampleRow | null>(null);
  const [copiedShowcaseEmailId, setCopiedShowcaseEmailId] = useState<string | null>(null);
  const [publicDigest, setPublicDigest] = useState<PublicDigestResponse | null>(null);
  const [referralHeadline, setReferralHeadline] = useState<string | null>(null);
  const showcaseCopyTimerRef = useRef<number | null>(null);
  const showcaseTriggerRef = useRef<HTMLElement | null>(null);
  const showcaseCloseBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    let active = true;
    apiClient
      .getPublicDigest(6)
      .then((res) => {
        if (active && res && Array.isArray(res.items)) {
          setPublicDigest(res);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!referralCode) {
      setReferralHeadline(null);
      return;
    }
    let active = true;
    apiClient
      .getPublicReferralOffer(referralCode)
      .then((offer) => {
        if (active && offer?.valid && offer.headline) {
          setReferralHeadline(offer.headline);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [referralCode]);

  useEffect(() => {
    return () => {
      if (showcaseCopyTimerRef.current !== null) {
        window.clearTimeout(showcaseCopyTimerRef.current);
      }
    };
  }, []);

  function openShowcaseRow(row: ShowcaseSampleRow, triggerEl?: HTMLElement | null) {
    showcaseTriggerRef.current =
      triggerEl ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    setCopiedShowcaseEmailId(null);
    setSelectedShowcaseRow(row);
  }

  function closeShowcaseModal() {
    setSelectedShowcaseRow(null);
    setCopiedShowcaseEmailId(null);
    const trigger = showcaseTriggerRef.current;
    showcaseTriggerRef.current = null;
    if (trigger && trigger.isConnected) {
      trigger.focus();
    }
  }

  useEffect(() => {
    if (!selectedShowcaseRow) return;
    showcaseCloseBtnRef.current?.focus();
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        closeShowcaseModal();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedShowcaseRow]);

  function focusSignIn() {
    const el = (document.getElementById("auth-email") ??
      document.getElementById("auth-code") ??
      document.getElementById("sign-in")) as HTMLElement | null;
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      if (typeof el.focus === "function") {
        setTimeout(() => el.focus(), 250);
      }
    }
  }

  const scenes = TIMELINE_SCENES;
  const showcaseRows = SHOWCASE_ROWS;

  return (
    <div className="min-h-screen bg-[var(--surface-paper)] text-[var(--ink-primary)] overflow-x-hidden">
      {loadError && (
        <Alert
          variant="warning"
          role="alert"
          className="rounded-none border-x-0 border-t-0 justify-center text-center text-xs py-2.5 flex-wrap"
        >
          <span>{loadError}</span>
          <div className="flex items-center gap-2">
            {onRetrySession && (
              <Button type="button" variant="obsidian" size="sm" onClick={onRetrySession}>
                Retry Workspace
              </Button>
            )}
            {onClearSession && (
              <Button type="button" variant="outline" size="sm" onClick={onClearSession}>
                Sign out
              </Button>
            )}
          </div>
        </Alert>
      )}

      {/* Editorial Sticky Navbar */}
      <header className="sticky top-0 z-40 backdrop-blur-xl border-b transition-colors bg-white/85 border-[var(--border-subtle)] text-[var(--ink-primary)]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <a href="#hero" className="flex items-center gap-2.5 group shrink-0">
            <span className="h-8 w-8 rounded-xl text-white inline-flex items-center justify-center shadow-xs group-hover:scale-[1.03] transition-transform bg-[var(--obsidian-950)]">
              <ShieldCheck className="w-4 h-4 text-[var(--cobalt-tint)]" />
            </span>
            <span className="font-semibold tracking-tight text-sm sm:text-base text-[var(--ink-primary)]">
              Job Outreach Copilot
            </span>
            <Badge variant="paper" className="hidden sm:inline-flex text-[10px]">
              Founder Direct
            </Badge>
          </a>

          <nav className="hidden lg:flex items-center gap-7 text-xs font-medium text-[var(--ink-secondary)]">
            <a href="#problem-solution" className="hover:text-[var(--ink-primary)] transition">
              Why Direct
            </a>
            <a href="#crm-showcase" className="hover:text-[var(--ink-primary)] transition">
              Outreach CRM
            </a>
            <a href="#how-it-works" className="hover:text-[var(--ink-primary)] transition">
              How it works
            </a>
            <a href="#zero-slop" className="hover:text-[var(--ink-primary)] transition">
              Draft Quality
            </a>
            <a href="#pricing" className="hover:text-[var(--ink-primary)] transition">
              Offerings
            </a>
            <a href="#faq" className="hover:text-[var(--ink-primary)] transition">
              FAQ
            </a>
          </nav>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={focusSignIn}
              className="hidden sm:inline-flex px-3.5 py-2"
            >
              Sign in
            </Button>
            <Button type="button" size="sm" onClick={focusSignIn} className="px-3.5 sm:px-4 py-2 rounded-xl">
              <span>Get started</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </Button>
            <button
              type="button"
              aria-label="Toggle navigation menu"
              aria-expanded={mobileNavOpen}
              onClick={() => setMobileNavOpen((prev) => !prev)}
              className="lg:hidden inline-flex items-center justify-center h-9 w-9 rounded-xl border border-[var(--border-subtle)] bg-white text-[var(--ink-primary)] hover:bg-[var(--surface-stone)] transition cursor-pointer"
            >
              {mobileNavOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
            </button>
          </div>
        </div>

        {mobileNavOpen && (
          <nav
            aria-label="Mobile sections"
            className="lg:hidden border-t border-[var(--border-subtle)] bg-white px-4 py-3 space-y-1 text-sm font-medium text-[var(--ink-primary)]"
          >
            {[
              { href: "#problem-solution", label: "Why Direct" },
              { href: "#crm-showcase", label: "Outreach CRM" },
              { href: "#how-it-works", label: "How it works" },
              { href: "#zero-slop", label: "Draft Quality" },
              { href: "#pricing", label: "Offerings" },
              { href: "#faq", label: "FAQ" },
            ].map((link) => (
              <a
                key={link.href}
                href={link.href}
                onClick={() => setMobileNavOpen(false)}
                className="block rounded-xl px-3 py-2.5 hover:bg-[var(--surface-stone)] transition"
              >
                {link.label}
              </a>
            ))}
          </nav>
        )}
      </header>

      {/* Hero Section (Editorial Candidate Direct) */}
      <section
        id="hero"
        className="relative overflow-hidden pt-10 sm:pt-20 pb-14 sm:pb-24 border-b transition-colors hero-grid-bg bg-gradient-to-b from-white via-white to-[var(--surface-stone)] text-[var(--ink-primary)] border-[var(--border-subtle)]"
      >
        <div className="max-w-5xl mx-auto px-4 sm:px-6">
          <div className="flex flex-wrap items-center justify-between gap-2.5 sm:gap-3 mb-6 sm:mb-8">
            <Badge variant="success" className="px-3 py-1.5 text-[11px] sm:text-xs shadow-2xs">
              <StatusIndicator state="active" size="sm" />
              <span>Morning Drops live • Zero blind sends</span>
            </Badge>
            <Badge variant="paper" className="px-3 py-1 text-[11px] font-medium">
              Built for Engineers, Designers &amp; Product Builders
            </Badge>
          </div>

          <h1 className="font-editorial text-[34px] sm:text-6xl lg:text-[68px] leading-[1.04] sm:leading-[1.03] max-w-4xl text-[var(--ink-primary)]">
            Skip the ATS queue. Text your copilot,{" "}
            <span className="relative inline-block">
              <span className="relative z-10">email the founder.</span>
              <span
                aria-hidden="true"
                className="absolute left-0 right-0 bottom-1 sm:bottom-1.5 h-3 sm:h-3.5 bg-[var(--peach-highlight)] -z-0 rounded-sm"
              />
            </span>
          </h1>

          <p className="mt-6 text-base sm:text-xl max-w-2xl leading-relaxed font-normal text-[var(--ink-secondary)]">
            A voice-first outreach copilot that turns your GitHub, portfolio, and resume into
            verified founder emails, approved by you in 5 seconds over iMessage, Slack, or
            Telegram.
          </p>

          {/* Hero Single-Input Pill Auth Capture */}
          <div className="mt-9">
            <AuthGate
              variant="hero"
              onAuthenticated={onAuthenticated}
              referralCode={referralCode}
              referralHeadline={referralHeadline}
            />
          </div>

          {/* Metrics Proof Strip */}
          <AnimatedGroup
            preset="blur-slide"
            className="mt-10 grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4"
          >
            <Card hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-[var(--ink-primary)]">
                <AnimatedNumber value={34.8} decimals={1} suffix="%" />
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-[var(--ink-secondary)]">
                Founder reply rate vs 1.4% ATS forms
              </div>
            </Card>
            <Card hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-[var(--ink-primary)]">
                4-12 min
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-[var(--ink-secondary)]">
                Natural send pacing + inbox warm-up
              </div>
            </Card>
            <Card hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-[var(--ink-primary)]">
                3 max
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-[var(--ink-secondary)]">
                Senders per founder every 14 days
              </div>
            </Card>
            <Card hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-[var(--success-ink)]">
                0 blind sends
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-[var(--ink-secondary)]">
                Explicit human approval before dispatch
              </div>
            </Card>
          </AnimatedGroup>
        </div>
      </section>

      {/* Problem vs. Solution (Warm Stone Band) */}
      <section
        id="problem-solution"
        className="bg-[var(--surface-stone)] py-16 sm:py-24 border-b border-[var(--border-subtle)]"
      >
        <InView className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <Badge variant="paper" className="px-3 py-1 uppercase tracking-[0.08em]">
              The Problem vs. Direct Proof
            </Badge>
            <h2 className="font-editorial text-3xl sm:text-5xl text-[var(--ink-primary)] mt-3 leading-[1.06]">
              Cold forms auto-reject. Verified proof lands in the founder&apos;s primary inbox.
            </h2>
          </div>

          <div className="mt-10 grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left: ATS Auto-rejected */}
            <Card hoverLift className="p-6 sm:p-7 shadow-xs flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[var(--border-subtle)]">
                  <div>
                    <div className="text-sm font-semibold text-[var(--ink-primary)]">
                      Traditional ATS &amp; Job Boards
                    </div>
                    <div className="text-xs text-[var(--ink-secondary)] mt-0.5">
                      600+ applicants per posting • automated keyword filters
                    </div>
                  </div>
                  <Badge variant="danger" className="text-xs">
                    1.4% reply rate
                  </Badge>
                </div>

                <div className="mt-4 divide-y divide-[var(--border-subtle)] text-sm">
                  {[
                    {
                      company: "Stripe",
                      role: "Backend Engineer",
                      status: "Auto-rejected (42s)",
                      tone: "danger" as const,
                    },
                    {
                      company: "Linear",
                      role: "Product Engineer",
                      status: "No response • 640 queued",
                      tone: "warning" as const,
                    },
                    {
                      company: "Vercel",
                      role: "GTM Engineer",
                      status: "ATS keyword mismatch",
                      tone: "danger" as const,
                    },
                    {
                      company: "Cursor",
                      role: "Founding Systems",
                      status: "Stalled in recruiter triage",
                      tone: "warning" as const,
                    },
                  ].map((row) => (
                    <div key={row.company} className="py-3.5 flex items-center justify-between gap-3">
                      <div>
                        <div className="font-semibold text-[var(--ink-primary)]">{row.company}</div>
                        <div className="text-xs text-[var(--ink-secondary)]">{row.role}</div>
                      </div>
                      <Badge variant={row.tone} className="text-xs">
                        {row.status}
                      </Badge>
                    </div>
                  ))}
                </div>
              </div>

              <div className="mt-5 pt-4 border-t border-[var(--border-subtle)] text-xs text-[var(--ink-secondary)] flex items-center gap-2">
                <X className="w-4 h-4 text-[var(--danger-ink)] shrink-0" />
                <span>
                  Buried beside hundreds of generic applications before a founder ever sees your
                  work.
                </span>
              </div>
            </Card>

            {/* Right: Founder Direct Gmail Thread */}
            <Card
              hoverLift
              className="border-[var(--border-strong)] p-6 sm:p-7 shadow-sm flex flex-col justify-between"
            >
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[var(--border-subtle)]">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="h-9 w-9 rounded-full bg-[var(--obsidian-950)] text-white text-xs font-bold flex items-center justify-center shrink-0">
                      JF
                    </span>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-[var(--ink-primary)] truncate">
                        Re: Open-source storage engine + Acme v0.9
                      </div>
                      <div className="text-xs text-[var(--ink-secondary)] truncate">
                        Jane Founder &lt;jane@acme.ai&gt; • Verified via yc.com
                      </div>
                    </div>
                  </div>
                  <Badge variant="success" className="text-xs">
                    Replied in 3h
                  </Badge>
                </div>

                {/* Sent Message */}
                <div className="mt-4 rounded-2xl bg-[var(--surface-stone)] border border-[var(--border-subtle)] p-4 text-xs sm:text-sm text-[var(--ink-primary)] space-y-2.5 leading-relaxed">
                  <div className="flex flex-wrap items-center gap-2 text-[11px] font-medium text-[var(--ink-secondary)]">
                    <Badge variant="paper">Founder Technical Pitch</Badge>
                    <Badge variant="paper">98 words • Verified proof</Badge>
                  </div>
                  <p>
                    Jane, saw your{" "}
                    <span className="bg-[var(--peach-highlight)]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                      v0.9 cold-restart latency note
                    </span>{" "}
                    on the Acme changelog.
                  </p>
                  <p>
                    I just shipped an{" "}
                    <span className="bg-[var(--peach-highlight)]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                      open-source storage engine hitting 100k ops/sec
                    </span>{" "}
                    (<span className="underline text-[var(--cobalt-600)]">github.com/alex/fast-store</span>)
                    with zero-copy compaction. Worth sending a 2-minute benchmark diff?
                  </p>
                  <p className="text-[var(--ink-secondary)]">Best, Alex</p>
                </div>

                {/* Founder Reply */}
                <div className="mt-3 rounded-2xl bg-[var(--success-bg)]/65 border border-[var(--success-ink)]/20 p-4 text-xs sm:text-sm text-[var(--ink-primary)]">
                  <div className="flex items-center justify-between text-[11px] font-semibold text-[var(--success-ink)] mb-1">
                    <span>Jane Founder • Primary Inbox</span>
                    <span>Today, 11:18 AM</span>
                  </div>
                  <p>
                    &ldquo;Hey Alex, actually read your compaction README this morning. Free
                    Thursday at 2pm PT for a quick technical chat?&rdquo;
                  </p>
                </div>
              </div>

              <div className="mt-5 pt-4 border-t border-[var(--border-subtle)] text-xs text-[var(--success-ink)] font-medium flex items-center gap-2">
                <Check className="w-4 h-4 shrink-0" />
                <span>
                  60-second Reply Prep Brief + 2 calendar-aware reply drafts pushed to your phone.
                </span>
              </div>
            </Card>
          </div>
        </InView>
      </section>

      {/* 4-Step Daily Loop Workflow Cards */}
      <section className="bg-white py-16 sm:py-24 border-b border-[var(--border-subtle)]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <Badge variant="neutral" className="px-3 py-1 uppercase tracking-[0.08em]">
              Voice-First Daily Loop
            </Badge>
            <h2 className="font-editorial text-3xl sm:text-5xl text-[var(--ink-primary)] mt-3 leading-[1.06]">
              Four texts a day. The same sharp copilot across iMessage, Slack, &amp; Telegram.
            </h2>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-5">
            {/* Step 1 */}
            <Card variant="stone" hoverLift className="p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[var(--ink-secondary)]">
                  STEP 01
                </div>
                <h3 className="text-base font-semibold text-[var(--ink-primary)] mt-1">
                  Drop links or a voice memo
                </h3>
                <div className="mt-4 space-y-2.5">
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2.5 text-xs shadow-xs">
                    <div className="flex items-center gap-2 font-medium">
                      <FileText className="w-3.5 h-3.5 shrink-0" />
                      <span>Alex_Rivera_CV.pdf</span>
                    </div>
                    <div className="text-[10px] text-white/85 mt-0.5">240 KB • PDF Attachment</div>
                  </div>
                  <VoiceMemoCard
                    durationSeconds={14}
                    transcription="“Target seed startups, keep emails under 4 lines.”"
                  />
                </div>
              </div>
              <p className="text-xs text-[var(--ink-secondary)] mt-5 leading-relaxed">
                Rapid bursts merge into one thought, and voice memos transcribe automatically.
              </p>
            </Card>

            {/* Step 2 */}
            <Card variant="stone" hoverLift className="p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[var(--ink-secondary)]">
                  STEP 02
                </div>
                <h3 className="text-base font-semibold text-[var(--ink-primary)] mt-1">
                  8:00 AM Morning Drop
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="mr-auto max-w-[95%] bg-white border border-[var(--border-subtle)] text-[var(--ink-primary)] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs shadow-2xs">
                    <div className="font-semibold">Acme AI (YC W25) • 94% match</div>
                    <div className="text-[11px] text-[var(--ink-secondary)] mt-0.5">
                      Contact: Jane Founder (yc.com/companies/acme-ai)
                    </div>
                    <div className="mt-2 bg-[var(--surface-stone)] rounded-xl p-2 text-[11px] border border-[var(--border-subtle)] leading-snug">
                      &ldquo;Saw your v0.9 latency note, shipped a storage engine hitting 100k
                      ops/s...&rdquo;
                    </div>
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      <span className="px-2 py-0.5 rounded-md bg-[var(--success-ink)] text-white text-[10px] font-semibold">
                        Approve
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-white text-[var(--ink-primary)] text-[10px] font-semibold border border-[var(--border-strong)]">
                        Edit
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-white text-[var(--ink-secondary)] text-[10px] font-semibold border border-[var(--border-strong)]">
                        Skip
                      </span>
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[var(--ink-secondary)] mt-5 leading-relaxed">
                Verified contacts only. Zero guessed addresses; public source URL on every lead.
              </p>
            </Card>

            {/* Step 3 */}
            <Card variant="stone" hoverLift className="p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[var(--ink-secondary)]">
                  STEP 03
                </div>
                <h3 className="text-base font-semibold text-[var(--ink-primary)] mt-1">
                  1-tap edit or global rule
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2 text-xs shadow-xs">
                    &ldquo;Always mention my zero-copy compaction benchmark, never say quick
                    chat.&rdquo;
                  </div>
                  <div className="mr-auto max-w-[95%] bg-white border border-[var(--border-subtle)] text-[var(--ink-primary)] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs shadow-2xs">
                    <div className="font-semibold text-[var(--success-ink)]">
                      Preference updated: Writing style
                    </div>
                    <div className="text-[11px] text-[var(--ink-secondary)] mt-1">
                      Draft refreshed in place &amp; queued with natural send spacing.
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[var(--ink-secondary)] mt-5 leading-relaxed">
                Preferences update cleanly in place, with no stale rules or contradictions.
              </p>
            </Card>

            {/* Step 4 */}
            <Card variant="stone" hoverLift className="p-5 flex flex-col justify-between">
              <div>
                <div className="text-[11px] font-mono font-semibold tracking-wider text-[var(--ink-secondary)]">
                  STEP 04
                </div>
                <h3 className="text-base font-semibold text-[var(--ink-primary)] mt-1">
                  60-sec Reply Prep Brief
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="mr-auto max-w-[95%] bg-white border border-[var(--border-subtle)] text-[var(--ink-primary)] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs space-y-1.5 shadow-2xs">
                    <div className="font-semibold text-[var(--cobalt-600)]">
                      Founder Reply Detected: Acme AI
                    </div>
                    <div className="text-[11px] text-[var(--ink-primary)]">
                      • $4.2M seed • 11 engineers • Hiring systems lead
                    </div>
                    <div className="text-[11px] text-[var(--ink-secondary)]">
                      • 3 likely questions + Thu 2:00 PM PT open slot
                    </div>
                    <div className="pt-1 flex gap-1.5">
                      <span className="px-2 py-0.5 rounded-md bg-[var(--cobalt-600)] text-white text-[10px] font-semibold">
                        Send Draft #1
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-[var(--surface-stone)] text-[var(--ink-primary)] text-[10px] font-semibold border border-[var(--border-subtle)]">
                        Draft #2
                      </span>
                    </div>
                  </div>
                </div>
              </div>
              <p className="text-xs text-[var(--ink-secondary)] mt-5 leading-relaxed">
                Follow-ups cancel automatically the instant you or the founder replies.
              </p>
            </Card>
          </div>
        </div>
      </section>

      {/* Live CRM & Thread Visibility Showcase */}
      <section
        id="crm-showcase"
        className="py-16 sm:py-24 border-b transition-colors bg-[var(--surface-stone)] text-[var(--ink-primary)] border-[var(--border-subtle)]"
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
            <div className="max-w-2xl">
              <Badge variant="paper" className="px-3 py-1 uppercase tracking-[0.08em]">
                Candidate Application CRM
              </Badge>
              <h2 className="font-editorial text-3xl sm:text-5xl mt-3 leading-[1.06] text-[var(--ink-primary)]">
                Every founder you pitched, exact email sent, and follow-up due window.
              </h2>
              <p className="mt-3 text-sm sm:text-base leading-relaxed text-[var(--ink-secondary)]">
                Approve 10 founder emails from chat in under a minute, then open your workspace CRM
                anytime to see who you emailed, how many days ago, the exact message sent, and when
                follow-ups are due.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Badge variant="success">
                <Clock className="w-3 h-3" />
                Sent X days ago + Due now
              </Badge>
              <Badge variant="obsidian">Full Sent-Email Thread Viewer</Badge>
            </div>
          </div>

          <Card variant="light" className="mt-8 p-4 sm:p-6 overflow-hidden">
            <div className="overflow-x-auto">
              <table className="block md:table w-full md:min-w-[760px] text-xs sm:text-sm">
                <thead className="hidden md:table-header-group text-left text-[11px] font-semibold uppercase tracking-[0.06em] bg-[var(--surface-stone)] text-[var(--ink-secondary)]">
                  <tr>
                    <th className="px-4 py-3 rounded-l-xl">Startup</th>
                    <th className="px-4 py-3">Founder &amp; Source</th>
                    <th className="px-4 py-3">Exact Email Sent</th>
                    <th className="px-4 py-3">Sent Timing</th>
                    <th className="px-4 py-3 rounded-r-xl">Follow-Up Status</th>
                  </tr>
                </thead>
                <tbody className="block md:table-row-group space-y-3 md:space-y-0">
                  {showcaseRows.map((row, idx) => {
                    const desktopCellBorder =
                      idx < showcaseRows.length - 1
                        ? "md:border-b md:border-[var(--border-subtle)]"
                        : "";

                    return (
                      <tr
                        key={row.company}
                        onClick={(e) => {
                          const rowBtn = e.currentTarget.querySelector("button");
                          openShowcaseRow(row, rowBtn);
                        }}
                        className="block md:table-row rounded-2xl border p-4 md:p-0 md:border-0 md:rounded-none cursor-pointer transition border-[var(--border-subtle)] bg-[var(--surface-stone)]/55 md:bg-transparent hover:bg-[var(--surface-input)]"
                      >
                        <td
                          className={`block md:table-cell px-0 pb-2 md:px-4 md:py-3.5 align-top ${desktopCellBorder}`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 md:block">
                            <div className="font-semibold text-[var(--ink-primary)]">
                              {row.company}
                            </div>
                            <Badge variant="info" className="md:mt-1 text-[10px]">
                              {row.signal}
                            </Badge>
                          </div>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top ${desktopCellBorder}`}
                        >
                          <div className="font-medium text-[var(--ink-primary)]">{row.contact}</div>
                          <div className="text-xs break-all sm:break-normal text-[var(--ink-secondary)]">
                            {row.email}
                          </div>
                          <div className="text-[11px] mt-0.5 break-all sm:break-normal text-[var(--ink-muted)]">
                            Source: {row.emailSource}
                          </div>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top md:max-w-[260px] ${desktopCellBorder}`}
                        >
                          <div className="font-medium break-words text-[var(--ink-primary)]">
                            {row.subject}
                          </div>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              openShowcaseRow(row, e.currentTarget);
                            }}
                            className="mt-1 inline-flex items-center gap-1 text-xs font-semibold hover:underline cursor-pointer text-left text-[var(--cobalt-600)]"
                          >
                            <Mail className="w-3 h-3 shrink-0" />
                            <span>Click to inspect full thread</span>
                          </button>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top tabular-nums md:whitespace-nowrap ${desktopCellBorder}`}
                        >
                          <div className="flex items-center gap-2 md:block">
                            <span className="font-medium text-[var(--ink-primary)]">
                              {row.sentAgo}
                            </span>
                            <span className="text-[11px] text-[var(--ink-secondary)]">
                              <span className="md:hidden">• </span>
                              {row.status}
                            </span>
                          </div>
                        </td>
                        <td
                          className={`block md:table-cell px-0 pt-2 md:px-4 md:py-3.5 align-top md:whitespace-nowrap ${desktopCellBorder}`}
                        >
                          <Badge variant={row.fupVariant}>{row.fup}</Badge>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      </section>

      {/* Obsidian Dark Live Product Story Scenes (Radix Tabs) */}
      <section
        id="how-it-works"
        className="bg-[var(--obsidian-950)] text-white py-20 sm:py-24 border-b border-white/10"
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <Tabs
            value={activeScene}
            onValueChange={(val) => setActiveScene(val as TimelineKey)}
          >
            <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-6">
              <div className="max-w-2xl">
                <Badge variant="darkLavender" className="px-3 py-1 text-xs">
                  <Sparkles className="w-3.5 h-3.5" />
                  Live Product Timeline
                </Badge>
                <h2 className="font-editorial text-3xl sm:text-5xl text-white mt-3 leading-[1.06]">
                  Watch one workspace go from raw links to founder replies.
                </h2>
              </div>

              <TabsList tone="obsidian" aria-label="Product timeline scenes" className="self-start">
                {(["immediately", "five_min", "week_one"] as TimelineKey[]).map((key) => (
                  <TabsTrigger
                    key={key}
                    id={`timeline-tab-${key}`}
                    value={key}
                    tone="obsidian"
                  >
                    {scenes[key].badge}
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>

            {(["immediately", "five_min", "week_one"] as TimelineKey[]).map((key) => {
              const tabScene = scenes[key];
              return (
                <TabsContent key={key} value={key} className="mt-10">
                  <Card
                    variant="obsidianElevated"
                    className="relative overflow-hidden shadow-2xl"
                  >
                    <Spotlight size={280} />
                    <BorderTrail size={84} />
                    {/* Sleek App Showcase Window Bar */}
                    <div className="relative z-10 px-6 py-3.5 border-b border-white/10 bg-[var(--obsidian-950)]/60 flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-3">
                        <div className="flex items-center gap-2" aria-hidden="true">
                          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
                          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
                          <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
                        </div>
                        <ThinkingPill
                          className="hidden sm:inline-flex"
                          steps={[
                            "Distilling Proof Cards",
                            "Verifying founder source",
                            "Drafting 98-word note",
                            "Ready for 1-tap approval",
                          ]}
                        />
                      </div>
                      <div className="text-[11px] font-mono text-slate-400">
                        Job Outreach Copilot • Job Hunt Workspace
                      </div>
                      <Badge variant="darkSuccess" className="text-[10px]">
                        <StatusIndicator state="active" size="sm" />
                        Guardrails Active
                      </Badge>
                    </div>

                    <div className="relative z-10 p-6 sm:p-8">
                      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-6 border-b border-white/10">
                        <div>
                          <div className="text-xs font-mono uppercase tracking-wider text-[var(--cobalt-tint)]">
                            {tabScene.badge}
                          </div>
                          <h3 className="text-xl sm:text-2xl font-semibold text-white mt-1 font-display">
                            {tabScene.title}
                          </h3>
                          <p className="text-sm text-slate-300 mt-1.5 max-w-2xl leading-relaxed">
                            {tabScene.subtitle}
                          </p>
                        </div>
                        <div className="shrink-0 inline-flex items-center gap-2.5 px-4 py-2.5 rounded-2xl bg-[var(--obsidian-950)] border border-[var(--obsidian-border)] self-start sm:self-auto">
                          <span className="text-xs text-slate-400">Needs you</span>
                          <span
                            className={`text-lg font-bold tabular-nums px-2.5 py-0.5 rounded-lg ${
                              tabScene.needsYou > 0
                                ? "bg-[var(--gold-accent)]/15 text-[var(--gold-accent)] border border-[var(--gold-accent)]/30"
                                : "bg-emerald-500/15 text-emerald-300 border border-emerald-400/20"
                            }`}
                          >
                            {tabScene.needsYou}
                          </span>
                        </div>
                      </div>

                      <div className="mt-6 grid grid-cols-1 md:grid-cols-3 gap-4">
                        {tabScene.items.map((item) => (
                          <div
                            key={item.label}
                            className="rounded-2xl bg-[var(--obsidian-950)]/85 border border-[var(--obsidian-border)] p-4 sm:p-5 flex flex-col justify-between gap-3 hover:border-[var(--cobalt-500)]/55 transition"
                          >
                            <div>
                              <div className="flex items-start justify-between gap-2">
                                <div className="text-sm font-semibold text-white break-words">
                                  {item.label}
                                </div>
                                <Badge
                                  variant={
                                    item.tone === "gold"
                                      ? "darkGold"
                                      : item.tone === "green"
                                        ? "darkSuccess"
                                        : "darkLavender"
                                  }
                                  className="tabular-nums"
                                >
                                  {item.status}
                                </Badge>
                              </div>
                              <p className="text-xs text-slate-400 mt-2.5 leading-relaxed">
                                {item.detail}
                              </p>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </Card>
                </TabsContent>
              );
            })}
          </Tabs>
        </div>
      </section>

      {/* Dark Contrast "Humanized emails. Not AI slop." Gmail Compose Critique */}
      <section
        id="zero-slop"
        className="bg-[var(--ink-primary)] text-[var(--obsidian-ink)] py-20 sm:py-24 border-b border-white/10"
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <Badge variant="darkPeach" className="px-3 py-1 uppercase tracking-[0.08em]">
              Crafted Outreach Engine
            </Badge>
            <h2 className="font-editorial text-3xl sm:text-5xl text-white mt-3 leading-[1.06]">
              Humanized emails. Not AI slop.
            </h2>
            <p className="mt-3 text-sm sm:text-base text-slate-300 leading-relaxed">
              Every draft opens with a real observation from the startup&apos;s homepage,
              changelog, or product release, pairs it with up to 2 concrete Proof Cards, strips
              generic fluff, and signs off cleanly in your exact voice.
            </p>
          </div>

          <div className="mt-10 grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Critique Mockup */}
            <Card variant="obsidian" className="p-6 space-y-4">
              <div className="flex items-center justify-between border-b border-white/10 pb-3">
                <div className="text-xs font-mono text-slate-400">
                  TYPICAL AUTOMATED COLD EMAIL (BLOCKED)
                </div>
                <Badge variant="danger">3 clichés flagged</Badge>
              </div>
              <div className="space-y-3.5 text-sm leading-relaxed text-slate-300">
                <p>
                  <span className="line-through text-rose-300/90">
                    I hope this email finds you well!
                  </span>{" "}
                  <Badge variant="warning" className="rounded align-middle">
                    Banned cliché
                  </Badge>
                </p>
                <p>
                  <span className="line-through text-rose-300/90">
                    I&apos;m reaching out because I&apos;m passionate about leveraging cutting-edge
                    synergies at your innovative company.
                  </span>{" "}
                  <Badge variant="warning" className="rounded align-middle">
                    No real proof
                  </Badge>
                </p>
                <p>
                  <span className="line-through text-rose-300/90">
                    Let me know if you&apos;d like to hop on a quick 15-minute call to explore
                    potential synergies!
                  </span>{" "}
                  <Badge variant="warning" className="rounded align-middle">
                    High-friction ask
                  </Badge>
                </p>
              </div>
            </Card>

            {/* Rewritten Gmail Window */}
            <Card
              variant="obsidianElevated"
              className="relative overflow-hidden p-6 space-y-4 border-[var(--cobalt-500)]/45"
            >
              <Spotlight size={240} />
              <div className="relative z-10 flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-3">
                <div>
                  <div className="text-xs font-mono text-[var(--cobalt-tint)]">
                    JOB OUTREACH COPILOT • PERSONAL GMAIL DRAFT
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">
                    To: jane@acme.ai • Subj: Open-source storage engine + Acme v0.9
                  </div>
                </div>
                <Badge variant="success">Verified • 98 words</Badge>
              </div>

              <div className="relative z-10 space-y-3 text-sm leading-relaxed text-slate-100">
                <p>
                  Jane, noticed in your{" "}
                  <span className="bg-[var(--peach-highlight)]/20 text-[var(--peach-highlight)] px-1.5 py-0.5 rounded box-decoration-clone">
                    v0.9 changelog
                  </span>{" "}
                  that cold-restart recovery still runs single-threaded.
                </p>
                <p>
                  I built an{" "}
                  <span className="bg-[var(--cobalt-tint)]/20 text-[var(--cobalt-tint)] px-1.5 py-0.5 rounded box-decoration-clone">
                    open-source storage engine (100k ops/sec, github.com/alex/fast-store)
                  </span>{" "}
                  that cut recovery latency by 63% using segmented hints.
                </p>
                <p>Want me to send over the 15-line recovery benchmark?</p>
                <p className="text-slate-400 pt-1">
                  Best,
                  <br />
                  Alex
                </p>
              </div>
            </Card>
          </div>

          {/* 3 Gmail Safety Promises */}
          <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <Mail className="w-5 h-5 text-[var(--cobalt-tint)]" />
              <h3 className="text-sm font-semibold text-white mt-3">Minimal Gmail Permissions</h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Requests only send and read-only access (plus optional Calendar availability). Never
                asks for inbox deletion or Drive access.
              </p>
            </div>
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <Lock className="w-5 h-5 text-[var(--cobalt-tint)]" />
              <h3 className="text-sm font-semibold text-white mt-3">
                Encrypted Credential Storage
              </h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Inbox permissions are encrypted at rest with automatic key rotation and 1-click
                instant disconnect from your dashboard.
              </p>
            </div>
            <div className="rounded-2xl bg-white/[0.04] border border-white/10 p-5 hover:border-white/20 transition">
              <ShieldCheck className="w-5 h-5 text-[var(--gold-accent)]" />
              <h3 className="text-sm font-semibold text-white mt-3">
                14-Day Warm-Up &amp; Spam Protection
              </h3>
              <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                Day 1-3 starts at 3 sends/day with natural 4-12 min spacing, while global bounce
                blocking and founder caps protect your domain.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* 3-Column Comparison Table */}
      <section className="bg-[var(--obsidian-950)] text-white py-20 sm:py-24 border-b border-white/10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <h2 className="font-editorial text-3xl sm:text-5xl text-white leading-[1.06]">
              Why builders switch from spreadsheets &amp; spam blasters.
            </h2>
          </div>

          <div className="mt-10 overflow-x-auto no-scrollbar rounded-2xl">
            <table className="w-full min-w-[640px] border-separate border-spacing-0 text-xs sm:text-sm">
              <thead>
                <tr className="text-left">
                  <th className="sticky left-0 z-10 bg-[var(--obsidian-950)] py-4 pr-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Capability
                  </th>
                  <th className="py-4 px-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Manual Cold Email
                  </th>
                  <th className="py-4 px-4 border-b border-white/10 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Generic Sequencers
                  </th>
                  <th className="py-4 pl-4 pr-4 text-xs font-semibold uppercase tracking-wider text-[var(--gold-accent)] bg-[var(--obsidian-850)] rounded-t-2xl border-t border-x border-b border-b-white/10 border-[var(--obsidian-border)]">
                    Outreach Copilot
                  </th>
                </tr>
              </thead>
              <tbody>
                {[
                  [
                    "Sending identity",
                    "Real Gmail (manual)",
                    "Burner domains / shared senders",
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
                    "Blind follow-ups keep firing",
                    "Smart reply detection + 60s Prep Brief",
                  ],
                ].map(([cap, manual, blaster, copilot], idx, arr) => {
                  const isLast = idx === arr.length - 1;
                  const rowBorder = isLast ? "" : "border-b border-white/10";
                  return (
                    <tr key={cap}>
                      <td
                        className={`sticky left-0 z-10 bg-[var(--obsidian-950)] py-4 pr-4 font-medium text-slate-200 ${rowBorder}`}
                      >
                        {cap}
                      </td>
                      <td className={`py-4 px-4 text-slate-400 ${rowBorder}`}>{manual}</td>
                      <td className={`py-4 px-4 text-slate-400 ${rowBorder}`}>{blaster}</td>
                      <td
                        className={`py-4 px-4 font-medium text-white bg-[var(--obsidian-850)] border-x border-[var(--obsidian-border)] ${
                          isLast ? "rounded-b-2xl border-b" : "border-b border-b-white/10"
                        }`}
                      >
                        <span className="inline-flex items-center gap-1.5">
                          <Check className="w-4 h-4 text-[var(--cobalt-tint)] shrink-0" />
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
      <section
        id="channels"
        className="bg-[var(--surface-stone)] py-16 sm:py-20 border-b border-[var(--border-subtle)]"
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
            <div>
              <Badge variant="paper" className="px-3 py-1 uppercase tracking-[0.08em]">
                Your Daily Surface
              </Badge>
              <h2 className="font-editorial text-3xl sm:text-4xl text-[var(--ink-primary)] mt-2">
                Pick your daily copilot channel.
              </h2>
            </div>
            <p className="text-xs sm:text-sm text-[var(--ink-secondary)] max-w-md">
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
                <Card key={ch.title} hoverLift className="p-5">
                  <div className="flex items-center justify-between gap-2">
                    <Icon className="w-5 h-5 text-[var(--cobalt-600)]" />
                    <Badge variant="neutral">{ch.badge}</Badge>
                  </div>
                  <h3 className="text-base font-semibold text-[var(--ink-primary)] mt-3.5">
                    {ch.title}
                  </h3>
                  <p className="text-xs text-[var(--ink-secondary)] mt-1.5 leading-relaxed">
                    {ch.desc}
                  </p>
                </Card>
              );
            })}
          </div>
        </div>
      </section>

      {/* Public Daily Startup Digest (Founders Blurred -> 1-Click Unlock) */}
      {publicDigest && publicDigest.items.length > 0 && (
        <section
          id="daily-digest"
          className="bg-[var(--surface-stone)] py-16 sm:py-20 border-b border-[var(--border-subtle)]"
        >
          <div className="max-w-6xl mx-auto px-4 sm:px-6 space-y-6">
            <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-3">
              <div>
                <Badge variant="peach" className="px-3 py-1 uppercase tracking-[0.08em]">
                  Public Daily Digest • {publicDigest.date_label}
                </Badge>
                <h2 className="font-editorial text-3xl sm:text-4xl text-[var(--ink-primary)] mt-3 leading-[1.08]">
                  Hiring &amp; Funded Startups Today
                </h2>
                <p className="text-sm text-[var(--ink-secondary)] mt-2 max-w-2xl">
                  Freshly funded and hiring teams updated daily. Sign in free to 1-click unlock
                  verified founder contacts and review a personalized intro draft.
                </p>
              </div>
              <Button
                type="button"
                variant="obsidian"
                size="sm"
                onClick={focusSignIn}
                className="rounded-xl self-start sm:self-auto"
              >
                <LockOpen className="w-3.5 h-3.5" />
                Unlock in Workspace
              </Button>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {publicDigest.items.map((item) => (
                <Card key={item.startup_id} className="p-5 flex flex-col justify-between gap-3">
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="font-semibold text-sm text-[var(--ink-primary)]">
                          {item.company_name}
                        </div>
                        <div className="text-xs font-mono text-[var(--ink-muted)]">
                          {item.domain}
                          {item.location ? ` • ${item.location}` : ""}
                        </div>
                      </div>
                      {item.funding_stage && (
                        <Badge variant="darkLavender">{item.funding_stage}</Badge>
                      )}
                    </div>
                    {item.funding_summary && (
                      <p className="text-xs text-[var(--ink-secondary)] leading-relaxed">
                        {item.funding_summary}
                      </p>
                    )}
                  </div>

                  <div className="pt-3 border-t border-[var(--border-subtle)] flex items-center justify-between gap-2">
                    <div className="text-xs min-w-0">
                      <span className="font-medium select-none blur-[2px]">
                        {item.founder_blurred_name}
                      </span>
                      <div className="text-[11px] text-[var(--ink-secondary)] truncate">
                        {item.founder_role ?? "Founder"} • {item.email_preview}
                      </div>
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="cobaltOutline"
                      onClick={focusSignIn}
                      className="rounded-xl shrink-0"
                    >
                      <LockOpen className="w-3.5 h-3.5" />
                      Unlock
                    </Button>
                  </div>
                </Card>
              ))}
            </div>
          </div>
        </section>
      )}

      {/* Pricing & Service Offerings Split */}
      <section id="pricing" className="bg-white py-20 sm:py-24 border-b border-[var(--border-subtle)]">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
            <div className="max-w-2xl">
              <Badge variant="neutral" className="px-3 py-1 uppercase tracking-[0.08em]">
                Job Seeker Offerings
              </Badge>
              <h2 className="font-editorial text-3xl sm:text-5xl text-[var(--ink-primary)] mt-3 leading-[1.06]">
                Start free to inspect drafts. Upgrade when you ship.
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
              <Badge variant="neutral" className="px-3 py-1 text-xs">
                Run it yourself: Free &amp; Weekly Sprint
              </Badge>
              <Badge variant="obsidian" className="px-3 py-1 text-xs">
                Job Seeker Pro: Full Copilot Suite
              </Badge>
            </div>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-3 gap-5">
            {/* FREE */}
            <Card variant="stone" hoverLift className="p-6 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-[var(--ink-primary)]">Free</div>
                  <Badge variant="paper">Starter</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-[var(--ink-primary)] tabular-nums">
                    $0
                  </span>
                  <span className="text-xs text-[var(--ink-secondary)]">/ forever</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[var(--ink-secondary)]">
                  0 Gmail sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-[var(--ink-secondary)]">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0 mt-0.5" />
                    <span>Daily matched startups &amp; verified founder names</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0 mt-0.5" />
                    <span>1 copy-paste personalized draft/day</span>
                  </li>
                </ul>
              </div>
              <Button
                type="button"
                variant="outline"
                size="md"
                onClick={focusSignIn}
                className="mt-6 w-full text-xs"
              >
                Start Free
              </Button>
            </Card>

            {/* WEEKLY_SPRINT */}
            <Card hoverLift className="p-6 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-[var(--ink-primary)]">
                    Weekly Sprint
                  </div>
                  <Badge variant="peach">Sprint Pass</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-[var(--ink-primary)] tabular-nums">
                    $7
                  </span>
                  <span className="text-xs text-[var(--ink-secondary)]">/ week</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[var(--cobalt-600)]">
                  10 sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-[var(--ink-secondary)]">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0 mt-0.5" />
                    <span>10 founder emails/day via your real Gmail</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--success-ink)] shrink-0 mt-0.5" />
                    <span>3 / 4 / 5-day follow-ups &amp; voice note edits</span>
                  </li>
                </ul>
              </div>
              <Button
                type="button"
                variant="obsidian"
                size="md"
                onClick={focusSignIn}
                className="mt-6 w-full text-xs"
              >
                Start Weekly Sprint
              </Button>
            </Card>

            {/* JOB_PRO */}
            <Card
              variant="obsidianElevated"
              hoverLift
              className="relative overflow-hidden p-6 flex flex-col justify-between border-[var(--cobalt-500)]/60 ring-1 ring-[var(--cobalt-500)]/30 shadow-xl"
            >
              <Spotlight size={220} />
              <BorderTrail size={72} />
              <div className="relative z-10">
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-white">Job Seeker Pro</div>
                  <Badge variant="darkGold">Most Popular</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$19</span>
                  <span className="text-xs text-slate-400">/ month</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[var(--cobalt-tint)]">
                  15 sends/day • 2 workspaces
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--cobalt-tint)] shrink-0 mt-0.5" />
                    <span>iMessage + Slack + Telegram copilot</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-[var(--cobalt-tint)] shrink-0 mt-0.5" />
                    <span>Custom playbooks, PDF resume &amp; 60s Reply Prep</span>
                  </li>
                </ul>
              </div>
              <Button
                type="button"
                variant="primary"
                size="md"
                onClick={focusSignIn}
                className="relative z-10 mt-6 w-full text-xs"
              >
                Choose Job Seeker Pro
              </Button>
            </Card>
          </div>

          {/* Offering Capabilities Summary */}
          <Card variant="stone" className="mt-8 p-5 sm:p-6">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-4 border-b border-[var(--border-subtle)]">
              <div className="text-sm font-semibold text-[var(--ink-primary)]">
                Included Service Level Breakdown
              </div>
              <div className="text-xs text-[var(--ink-secondary)]">
                Every paid tier includes 14-day warm-up protection, bounce recovery, and 1-tap
                approval.
              </div>
            </div>
            <div className="mt-4 grid grid-cols-1 sm:grid-cols-3 gap-4 text-xs">
              <div>
                <div className="font-semibold text-[var(--ink-primary)]">Free ($0)</div>
                <p className="mt-1 text-[var(--ink-secondary)]">
                  Inspect matched startups, verified contact sources, and 1 daily copy-paste draft.
                </p>
              </div>
              <div>
                <div className="font-semibold text-[var(--ink-primary)]">
                  Weekly Sprint ($7/wk)
                </div>
                <p className="mt-1 text-[var(--ink-secondary)]">
                  10 Gmail sends/day, Day +3/+7/+12 follow-ups, voice edits, and 60s Reply Prep
                  Briefs.
                </p>
              </div>
              <div>
                <div className="font-semibold text-[var(--ink-primary)]">
                  Job Seeker Pro ($19/mo)
                </div>
                <p className="mt-1 text-[var(--ink-secondary)]">
                  15 sends/day, 2 workspaces, custom playbooks, and per-lead 1-page tailored PDF
                  resume attachments.
                </p>
              </div>
            </div>
          </Card>
        </div>
      </section>

      {/* FAQ Radix Accordion */}
      <section
        id="faq"
        className="bg-[var(--surface-stone)] py-16 sm:py-24 border-b border-[var(--border-subtle)]"
      >
        <div className="max-w-4xl mx-auto px-4 sm:px-6">
          <h2 className="font-editorial text-3xl sm:text-5xl text-[var(--ink-primary)] text-center">
            Frequently asked questions
          </h2>
          <Accordion type="single" collapsible className="mt-10 space-y-3">
            {FAQ_ITEMS.map((item, idx) => (
              <AccordionItem key={item.q} value={`faq-${idx}`}>
                <AccordionTrigger>{item.q}</AccordionTrigger>
                <AccordionContent>{item.a}</AccordionContent>
              </AccordionItem>
            ))}
          </Accordion>
        </div>
      </section>

      {/* Dark Editorial Footer */}
      <footer className="bg-[var(--obsidian-950)] text-slate-300 py-14">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 flex flex-col md:flex-row md:items-center md:justify-between gap-8">
          <div className="max-w-md">
            <div className="flex items-center gap-2.5">
              <span className="h-8 w-8 rounded-xl bg-[var(--obsidian-850)] border border-[var(--obsidian-border)] inline-flex items-center justify-center">
                <ShieldCheck className="w-4 h-4 text-[var(--cobalt-tint)]" />
              </span>
              <span className="font-semibold text-white">Job Outreach Copilot</span>
            </div>
            <p className="mt-3 text-xs text-slate-400 leading-relaxed">
              Voice-first founder outreach for job seekers. Private workspace isolation, encrypted
              Gmail access, and human approval before every send.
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
            <Button type="button" size="sm" onClick={focusSignIn} className="rounded-xl px-4 py-2">
              <span>Get Started Free</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </Button>
          </div>
        </div>
        <div className="max-w-6xl mx-auto px-4 sm:px-6 mt-10 pt-6 border-t border-white/10 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[11px] text-slate-500">
          <span>Job Outreach Copilot • Human-approved founder outreach from your own Gmail</span>
          <span>Private workspaces • Minimal permissions • 1-click disconnect</span>
        </div>
      </footer>

      {/* Interactive Sample CRM Thread Inspection Drawer */}
      {selectedShowcaseRow && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-end bg-black/55 backdrop-blur-xs"
          onClick={closeShowcaseModal}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="showcase-thread-dialog-title"
            className="h-[100dvh] w-full max-w-2xl shadow-2xl border-l flex flex-col overflow-hidden bg-white text-[var(--ink-primary)] border-[var(--border-subtle)]"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="px-4 sm:px-6 py-4 sm:py-5 border-b flex items-start justify-between gap-4 bg-[var(--surface-stone)] border-[var(--border-subtle)]">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h3
                    id="showcase-thread-dialog-title"
                    className="text-lg sm:text-xl font-semibold font-display truncate text-[var(--ink-primary)]"
                  >
                    {selectedShowcaseRow.company}
                  </h3>
                  <Badge variant={selectedShowcaseRow.fupVariant}>
                    {selectedShowcaseRow.fup}
                  </Badge>
                  <Badge variant="info">{selectedShowcaseRow.signal}</Badge>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-[var(--ink-secondary)]">
                  <span>{selectedShowcaseRow.domain}</span>
                  <span>•</span>
                  <span>{selectedShowcaseRow.contact}</span>
                  <span>•</span>
                  <span className="font-mono break-all">{selectedShowcaseRow.email}</span>
                </div>
              </div>
              <button
                ref={showcaseCloseBtnRef}
                type="button"
                aria-label="Close sample thread preview"
                onClick={closeShowcaseModal}
                className="p-2 rounded-xl border transition cursor-pointer shrink-0 border-[var(--border-subtle)] bg-white text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Modal Body */}
            <div className="flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6 pb-[max(1.5rem,env(safe-area-inset-bottom))] space-y-5">
              <Card variant="stone" className="p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
                    Match Rationale &amp; Verified Source
                  </span>
                  <Badge variant="paper" className="tabular-nums">
                    {selectedShowcaseRow.matchScore}% fit
                  </Badge>
                </div>
                <p className="text-sm leading-relaxed text-[var(--ink-primary)]">
                  {selectedShowcaseRow.matchReason}
                </p>
                <div className="inline-flex items-center gap-1 text-xs font-medium text-[var(--cobalt-600)]">
                  <ExternalLink className="w-3 h-3" />
                  <span>Verified source: {selectedShowcaseRow.emailSource}</span>
                </div>
              </Card>

              <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="text-xs font-semibold uppercase tracking-[0.06em] text-[var(--ink-secondary)]">
                    Full Thread Preview ({selectedShowcaseRow.messages.length} messages)
                  </h4>
                  <Badge variant="obsidian">Sample CRM Thread</Badge>
                </div>

                {selectedShowcaseRow.messages.map((msg) => (
                  <Card
                    key={msg.id}
                    variant="light"
                    className={`p-4 sm:p-5 space-y-3 ${
                      msg.kind === "reply" ? "border-[var(--success-ink)]/30" : ""
                    }`}
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-[var(--border-subtle)]">
                      <div className="min-w-0 flex-1 max-w-full">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge
                            variant={
                              msg.kind === "reply"
                                ? "success"
                                : msg.kind === "queued"
                                  ? "peach"
                                  : "obsidian"
                            }
                            className="whitespace-normal text-left max-w-full"
                          >
                            {msg.stepLabel}
                          </Badge>
                          {msg.playbook && <Badge variant="neutral">{msg.playbook}</Badge>}
                          {msg.hasResumeAttachment && (
                            <Badge variant="info">
                              <Paperclip className="w-3 h-3" />
                              Resume PDF attached
                            </Badge>
                          )}
                        </div>
                        <div className="mt-2 text-sm font-semibold break-words text-[var(--ink-primary)]">
                          {msg.subject}
                        </div>
                        <div className="text-xs mt-0.5 break-words text-[var(--ink-secondary)]">
                          {msg.senderOrRecipient} • {msg.timingLabel}
                        </div>
                      </div>

                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => {
                          if (navigator.clipboard?.writeText) {
                            void navigator.clipboard
                              .writeText(`Subject: ${msg.subject}\n\n${msg.body}`)
                              .catch(() => undefined);
                          }
                          setCopiedShowcaseEmailId(msg.id);
                          if (showcaseCopyTimerRef.current !== null) {
                            window.clearTimeout(showcaseCopyTimerRef.current);
                          }
                          showcaseCopyTimerRef.current = window.setTimeout(() => {
                            setCopiedShowcaseEmailId((prev) => (prev === msg.id ? null : prev));
                            showcaseCopyTimerRef.current = null;
                          }, 2000);
                        }}
                      >
                        {copiedShowcaseEmailId === msg.id ? (
                          <>
                            <Check className="w-3.5 h-3.5 text-emerald-500" />
                            Copied
                          </>
                        ) : (
                          <>
                            <Copy className="w-3.5 h-3.5" />
                            Copy email
                          </>
                        )}
                      </Button>
                    </div>

                    <div
                      className={`rounded-xl border p-4 text-sm whitespace-pre-wrap leading-relaxed ${
                        msg.kind === "reply"
                          ? "bg-[var(--success-bg)]/55 border-[var(--success-ink)]/20 text-[var(--ink-primary)]"
                          : "bg-[var(--surface-input)] border-[var(--border-subtle)] text-[var(--ink-primary)]"
                      }`}
                    >
                      {msg.body}
                    </div>

                    {msg.proofPoints && msg.proofPoints.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--ink-secondary)]">
                        <FileText className="w-3.5 h-3.5 text-[var(--cobalt-600)]" />
                        <span>Proof cards referenced:</span>
                        {msg.proofPoints.map((pp) => (
                          <Badge key={pp} variant="paper" className="font-mono text-[10px]">
                            {pp}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </Card>
                ))}
              </div>
            </div>

            {/* Modal Footer */}
            <div className="px-5 sm:px-6 py-4 border-t flex flex-wrap items-center justify-between gap-3 bg-[var(--surface-stone)] border-[var(--border-subtle)]">
              <span className="text-xs text-[var(--ink-secondary)]">
                Every sent thread &amp; Day +3/+7/+12 follow-up stays inspectable in your live CRM.
              </span>
              <Button
                type="button"
                variant="primary"
                size="sm"
                onClick={() => {
                  closeShowcaseModal();
                  focusSignIn();
                }}
              >
                <span>Start with your own links</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
