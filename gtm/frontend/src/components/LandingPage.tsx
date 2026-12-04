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
  Radar,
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
    title: "Distill your product docs & case studies into Proof Cards",
    needsYou: 0,
    subtitle:
      "Drop your product homepage, changelog, or customer case studies. We turn live buyer outcomes into concise Proof Cards with verifiable links.",
    items: [
      {
        label: "tracepilot.dev/case/vektor",
        detail: "48% fewer flaky test reruns • Customer quote + live metric",
        status: "2 Proof Cards",
        tone: "green",
      },
      {
        label: "tracepilot.dev/changelog",
        detail: "Zero-config GitHub integration • 90-second sandbox setup",
        status: "Verified URL",
        tone: "lavender",
      },
      {
        label: "TracePilot_Overview.pdf",
        detail: "One-pager indexed • Attached only when a buyer asks for details",
        status: "Encrypted",
        tone: "gold",
      },
    ],
  },
  five_min: {
    badge: "About 5 minutes",
    title: "Signal-triggered buyer drops arrive in Slack or iMessage",
    needsYou: 3,
    subtitle:
      "Spot launches, new funding rounds, and team growth triggers, then send personalized notes from your real Gmail only after 1-tap approval.",
    items: [
      {
        label: "Northstar Dev • Head of Eng",
        detail: "Signal: Product Hunt v2 launch • Verified on northstar.dev/team",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Beacon Cloud • VP Product",
        detail: "Signal: $6M Seed announced • 14-day outreach check: 1/3 slots",
        status: "Needs you",
        tone: "gold",
      },
      {
        label: "Natural Send Pacing",
        detail: "4-12 min spaced delivery • Domain warm-up guardrails active",
        status: "Armed",
        tone: "lavender",
      },
    ],
  },
  week_one: {
    badge: "Week 1 onward",
    title: "Campaign reply analytics & automatic thread protection",
    needsYou: 1,
    subtitle:
      "See which outreach playbook earns the highest buyer reply rate while automatic out-of-office pauses and bounce recovery protect your domain.",
    items: [
      {
        label: "Product Beta Invite",
        detail: "18 sent • 7 buyer replies • Launch-day observation hook",
        status: "38.9% reply",
        tone: "green",
      },
      {
        label: "B2B Partnership",
        detail: "19 sent • 5 buyer replies • Day +3/+7/+12 fresh-proof follow-ups",
        status: "26.3% reply",
        tone: "lavender",
      },
      {
        label: "OOO & Bounce Recovery",
        detail: "2 threads paused for buyer return • 1 bounce routed to co-founder",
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
    company: "Northstar Dev",
    domain: "northstar.dev",
    signal: "Product Hunt v2",
    contact: "Maya Kim • Head of Eng",
    email: "maya@northstar.dev",
    emailSource: "northstar.dev/team",
    subject: "Cut CI flake rate 48% after your launch",
    sentAgo: "Sent 3 days ago",
    status: "Active",
    fup: "Follow-up due now",
    fupVariant: "darkGold",
    matchScore: 93,
    matchReason:
      "Northstar Dev launched v2 on Product Hunt yesterday with rising PR volume and public CI workflows.",
    messages: [
      {
        id: "northstar-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 3 days ago",
        playbook: "Product Beta Invite",
        subject: "Cut CI flake rate 48% after your launch",
        senderOrRecipient: "To: maya@northstar.dev",
        body:
          "Maya, congrats on the Northstar v2 launch on Product Hunt yesterday.\n\n" +
          "We helped Vektor cut flaky CI reruns by 48% right after their v2 release (tracepilot.dev/case/vektor).\n\n" +
          "Want a 90-second sandbox run against your public repository?\n\nBest,\nAlex",
        proofPoints: ["tracepilot.dev/case/vektor", "48% fewer flaky reruns"],
      },
      {
        id: "northstar-step-1",
        kind: "queued",
        stepLabel: "Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)",
        timingLabel: "Due now • Fresh unused Proof Card",
        playbook: "Product Beta Invite",
        subject: "Re: Cut CI flake rate 48% after your launch",
        senderOrRecipient: "To: maya@northstar.dev (in-thread reply)",
        body:
          "Maya, quick note in case launch week buried this: we just shipped a zero-config GitHub integration (tracepilot.dev/changelog) that runs read-only in 90 seconds without touching your existing runners.\n\n" +
          "Happy to send your team's sandbox preview link.\n\nBest,\nAlex",
        proofPoints: ["tracepilot.dev/changelog"],
      },
    ],
  },
  {
    company: "Beacon Cloud",
    domain: "beaconcloud.io",
    signal: "$6M Seed",
    contact: "Devon Park • VP Product",
    email: "devon@beaconcloud.io",
    emailSource: "beaconcloud.io/about",
    subject: "90s sandbox for Beacon onboarding",
    sentAgo: "Sent 1 day ago",
    status: "Replied",
    fup: "Replied (stopped)",
    fupVariant: "darkSuccess",
    matchScore: 91,
    matchReason:
      "$6M Seed funding announcement highlighted faster enterprise developer onboarding as Q1 priority.",
    messages: [
      {
        id: "beacon-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 1 day ago",
        playbook: "B2B Partnership",
        subject: "90s sandbox for Beacon onboarding",
        senderOrRecipient: "To: devon@beaconcloud.io",
        body:
          "Devon, congrats on Beacon Cloud's $6M seed round.\n\n" +
          "Teams scaling post-seed use our zero-config GitHub integration (tracepilot.dev/changelog) to spot flaky test regressions before customer trials hit friction.\n\n" +
          "Open to trying a 90-second sandbox link with your infra lead?\n\nBest,\nAlex",
        proofPoints: ["tracepilot.dev/changelog"],
      },
      {
        id: "beacon-reply-1",
        kind: "reply",
        stepLabel: "Buyer Reply Detected • Follow-Ups Halted",
        timingLabel: "Replied 14 hours ago • 60s Prep Brief sent",
        subject: "Re: 90s sandbox for Beacon onboarding",
        senderOrRecipient: "From: Devon Park <devon@beaconcloud.io>",
        body:
          "Hey Alex, timing is spot on post-seed. Send over the 90s sandbox link and let's loop in our infra lead for Thursday afternoon.",
      },
    ],
  },
  {
    company: "Arcane Metrics",
    domain: "arcanemetrics.com",
    signal: "Hiring DevRel",
    contact: "Elena Ross • Co-Founder",
    email: "elena@arcanemetrics.com",
    emailSource: "arcanemetrics.com/company",
    subject: "Co-marketing benchmark for Arcane",
    sentAgo: "Sent 2 days ago",
    status: "Active",
    fup: "Due tomorrow (Step 1/3)",
    fupVariant: "darkLavender",
    matchScore: 88,
    matchReason:
      "Arcane Metrics is expanding DevRel and publishing engineering reliability benchmarks.",
    messages: [
      {
        id: "arcane-step-0",
        kind: "sent",
        stepLabel: "Initial Outreach (Day 0)",
        timingLabel: "Sent 2 days ago",
        playbook: "B2B Partnership",
        subject: "Co-marketing benchmark for Arcane",
        senderOrRecipient: "To: elena@arcanemetrics.com",
        body:
          "Elena, saw Arcane Metrics is hiring its first DevRel lead to grow engineering benchmark content.\n\n" +
          "We just published real CI stability numbers with Vektor (tracepilot.dev/case/vektor) showing a 48% drop in rerun waste.\n\n" +
          "Would you be open to a quick joint reliability benchmark?\n\nBest,\nAlex",
        proofPoints: ["tracepilot.dev/case/vektor"],
      },
      {
        id: "arcane-step-1",
        kind: "queued",
        stepLabel: "Follow-Up #1 (Day +3 • Scheduled Tomorrow)",
        timingLabel: "Scheduled in 24h • Auto-cancels on reply",
        playbook: "B2B Partnership",
        subject: "Re: Co-marketing benchmark for Arcane",
        senderOrRecipient: "To: elena@arcanemetrics.com (in-thread reply)",
        body:
          "Elena, sharing our 1-page partner overview (TracePilot_Overview.pdf) with sample anonymized datasets we can plug straight into an Arcane benchmark post.\n\n" +
          "Let me know if worth a quick look.\n\nBest,\nAlex",
        proofPoints: ["TracePilot_Overview.pdf"],
      },
    ],
  },
];

const FAQ_ITEMS = [
  {
    q: "Does GTM Outreach Copilot ever send an email without my approval?",
    a: "Never by default. Every cold buyer email pauses and waits for your explicit 1-tap approval (or quick voice edit) in Slack, iMessage, or Telegram. Follow-ups also wait for your approval unless you turn on auto-send.",
  },
  {
    q: "Why does Gmail only request send and read-only permissions?",
    a: "We follow strict minimal-permission principles so your inbox stays yours. Sending from your real Gmail delivers higher primary-inbox placement than shared burner domains, access is encrypted at rest, and you can disconnect in one click.",
  },
  {
    q: "What is the 14-day contact anti-saturation cap?",
    a: "When multiple GTM teams target the same freshly funded startup, we cap outreach to at most 3 senders per contact every 14 days and route additional matches to another verified decision-maker. That prevents inbox fatigue and protects everyone's deliverability.",
  },
  {
    q: "How does the decision-maker waterfall adapt by company size?",
    a: "At 1-30 person startups we route directly to Founders/CTOs; at 31-200 orgs we target VPs and Heads of Engineering/Product; and at 200+ companies we match GTM, DevRel, or functional leads with verified public sources.",
  },
  {
    q: "Can my team run multiple GTM campaign workspaces?",
    a: "Yes. GTM Growth supports up to 5 separate campaign workspaces so you can test distinct buyer personas, product lines, and A/B outreach playbooks side by side.",
  },
  {
    q: "How do Day +3, +7, and +12 follow-ups avoid repeating the same pitch?",
    a: "Each conversation tracks which case studies and metrics you have already shared. Follow-ups automatically pick an unused Proof Card and reply inline inside your original Gmail thread, stopping the instant you or the buyer replies.",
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

  return (
    <div className="min-h-screen bg-[var(--obsidian-950)] text-[var(--obsidian-ink)] overflow-x-hidden">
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

      {/* Obsidian Sticky Navbar */}
      <header className="sticky top-0 z-40 backdrop-blur-xl border-b transition-colors bg-[var(--obsidian-950)]/90 border-white/10 text-white">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <a href="#hero" className="flex items-center gap-2.5 group shrink-0">
            <span className="h-8 w-8 rounded-xl text-white inline-flex items-center justify-center shadow-xs group-hover:scale-[1.03] transition-transform bg-[var(--obsidian-850)] border border-[var(--obsidian-border)]">
              <ShieldCheck className="w-4 h-4 text-[var(--cobalt-tint)]" />
            </span>
            <span className="font-semibold tracking-tight text-sm sm:text-base text-white">
              GTM Outreach Copilot
            </span>
            <Badge variant="darkLavender" className="hidden sm:inline-flex text-[10px]">
              GTM Command
            </Badge>
          </a>

          <nav className="hidden lg:flex items-center gap-7 text-xs font-medium text-slate-300">
            <a href="#problem-solution" className="hover:text-white transition">
              Why Direct
            </a>
            <a href="#crm-showcase" className="hover:text-white transition">
              Outreach CRM
            </a>
            <a href="#how-it-works" className="hover:text-white transition">
              How it works
            </a>
            <a href="#zero-slop" className="hover:text-white transition">
              Draft Quality
            </a>
            <a href="#pricing" className="hover:text-white transition">
              Offerings
            </a>
            <a href="#faq" className="hover:text-white transition">
              FAQ
            </a>
          </nav>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outlineDark"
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
              className="lg:hidden inline-flex items-center justify-center h-9 w-9 rounded-xl border border-white/15 bg-[var(--obsidian-850)] text-white hover:bg-white/10 transition cursor-pointer"
            >
              {mobileNavOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
            </button>
          </div>
        </div>

        {mobileNavOpen && (
          <nav
            aria-label="Mobile sections"
            className="lg:hidden border-t border-white/10 bg-[var(--obsidian-950)] px-4 py-3 space-y-1 text-sm font-medium text-slate-200"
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
                className="block rounded-xl px-3 py-2.5 hover:bg-white/10 hover:text-white transition"
              >
                {link.label}
              </a>
            ))}
          </nav>
        )}
      </header>

      {/* Hero Section (Obsidian Command) */}
      <section
        id="hero"
        className="relative overflow-hidden pt-10 sm:pt-20 pb-14 sm:pb-24 border-b transition-colors obsidian-grid-bg text-white border-white/10"
      >
        <div className="max-w-5xl mx-auto px-4 sm:px-6">
          <div className="flex flex-wrap items-center justify-between gap-2.5 sm:gap-3 mb-6 sm:mb-8">
            <Badge variant="darkSuccess" className="px-3 py-1.5 text-[11px] sm:text-xs shadow-2xs">
              <StatusIndicator state="active" size="sm" />
              <span>Buying-signal triggers live • Zero blind sends</span>
            </Badge>
            <Badge variant="darkGold" className="px-3 py-1 text-[11px] font-semibold">
              B2B Product Marketing &amp; Signal GTM
            </Badge>
          </div>

          <h1 className="font-editorial text-[34px] sm:text-6xl lg:text-[68px] leading-[1.04] sm:leading-[1.03] max-w-4xl text-white">
            Skip the spray-and-pray blaster.{" "}
            <span className="relative inline-block">
              <span className="relative z-10">Close from your real Gmail.</span>
              <span
                aria-hidden="true"
                className="absolute left-0 right-0 bottom-1 sm:bottom-1.5 h-3 sm:h-3.5 bg-[var(--cobalt-500)]/45 -z-0 rounded-sm"
              />
            </span>
          </h1>

          <p className="mt-6 text-base sm:text-xl max-w-2xl leading-relaxed font-normal text-slate-300">
            Spot launch, YC, funding, and hiring triggers, match verified buyer contacts with public
            sources, and run thoughtful B2B outreach from your real Gmail with 1-tap approval.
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

          {/* Live Signal Radar Strip */}
          <div className="mt-8 rounded-2xl border border-[var(--obsidian-border)] bg-[var(--obsidian-900)]/90 p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 text-xs">
              <Radar className="w-4 h-4 text-[var(--cobalt-tint)] shrink-0" />
              <span className="font-semibold text-white">Live Trigger Signals:</span>
              <div className="flex flex-wrap gap-1.5">
                <Badge variant="darkLavender">Product Hunt Launches</Badge>
                <Badge variant="darkGold">YC &amp; Fresh Seed/A</Badge>
                <Badge variant="darkSuccess">Eng Hiring Intent</Badge>
              </div>
            </div>
            <div className="text-xs font-semibold text-[var(--gold-accent)]">
              Needs you: 3 buyer drafts ready
            </div>
          </div>

          {/* Metrics Proof Strip */}
          <AnimatedGroup
            preset="blur-slide"
            className="mt-10 grid grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4"
          >
            <Card variant="obsidian" hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-white">
                <AnimatedNumber value={31.4} decimals={1} suffix="%" />
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-slate-400">
                Signal-triggered reply vs 1.2% blasts
              </div>
            </Card>
            <Card variant="obsidian" hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-white">
                4-12 min
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-slate-400">
                Natural send pacing + inbox warm-up
              </div>
            </Card>
            <Card variant="obsidian" hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-white">
                3 max
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-slate-400">
                Senders per buyer every 14 days
              </div>
            </Card>
            <Card variant="obsidian" hoverLift className="p-4 sm:p-5 rounded-2xl h-full">
              <div className="text-xl sm:text-3xl font-bold tracking-tight tabular-nums text-emerald-300">
                0 blind sends
              </div>
              <div className="text-xs font-medium mt-1.5 leading-snug text-slate-400">
                Explicit human approval before dispatch
              </div>
            </Card>
          </AnimatedGroup>
        </div>
      </section>

      {/* Problem vs. Solution (Warm Stone Band) */}
      <section
        id="problem-solution"
        className="bg-[var(--surface-stone)] py-16 sm:py-24 border-b border-[var(--border-subtle)] text-[var(--ink-primary)]"
      >
        <InView className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="max-w-2xl">
            <Badge variant="paper" className="px-3 py-1 uppercase tracking-[0.08em]">
              The Problem vs. Direct Proof
            </Badge>
            <h2 className="font-editorial text-3xl sm:text-5xl text-[var(--ink-primary)] mt-3 leading-[1.06]">
              Burner blasts hit spam. Signal-driven proof lands in the buyer&apos;s primary inbox.
            </h2>
          </div>

          <div className="mt-10 grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left: Blast table */}
            <Card hoverLift className="p-6 sm:p-7 shadow-xs flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[var(--border-subtle)]">
                  <div>
                    <div className="text-sm font-semibold text-[var(--ink-primary)]">
                      Spray-and-Pray Outbound Sequencers
                    </div>
                    <div className="text-xs text-[var(--ink-secondary)] mt-0.5">
                      Shared burner domains • unverified scraped lists
                    </div>
                  </div>
                  <Badge variant="danger" className="text-xs">
                    1.2% reply rate
                  </Badge>
                </div>

                <div className="mt-4 divide-y divide-[var(--border-subtle)] text-sm">
                  {[
                    {
                      company: "Series A SaaS List",
                      role: "2,400 scraped contacts",
                      status: "14% hard bounce rate",
                      tone: "danger" as const,
                    },
                    {
                      company: "Burner Domain #3",
                      role: "300 blasts/day",
                      status: "Landed in Promotions",
                      tone: "warning" as const,
                    },
                    {
                      company: "Generic AI Opener",
                      role: "Template personalization",
                      status: "Flagged as template spam",
                      tone: "danger" as const,
                    },
                    {
                      company: "Rigid Sequence",
                      role: "Missed OOO return",
                      status: "Follow-up fired blindly",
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
                  Buried beside generic blasts or filtered before a decision-maker ever sees your
                  proof.
                </span>
              </div>
            </Card>

            {/* Right: Buyer Direct Gmail Thread */}
            <Card
              hoverLift
              className="border-[var(--border-strong)] p-6 sm:p-7 shadow-sm flex flex-col justify-between"
            >
              <div>
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-[var(--border-subtle)]">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className="h-9 w-9 rounded-full bg-[var(--obsidian-950)] text-white text-xs font-bold flex items-center justify-center shrink-0">
                      MK
                    </span>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-[var(--ink-primary)] truncate">
                        Re: Cut CI flake rate 48% after your launch
                      </div>
                      <div className="text-xs text-[var(--ink-secondary)] truncate">
                        Maya Kim &lt;maya@northstar.dev&gt; • Verified via Changelog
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
                    <Badge variant="paper">Product Beta Invite</Badge>
                    <Badge variant="paper">98 words • Verified proof</Badge>
                  </div>
                  <p>
                    Maya, congrats on the{" "}
                    <span className="bg-[var(--peach-highlight)]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                      Northstar v2 product launch
                    </span>{" "}
                    on Product Hunt yesterday.
                  </p>
                  <p>
                    We helped{" "}
                    <span className="bg-[var(--peach-highlight)]/70 px-1 py-0.5 rounded box-decoration-clone font-medium">
                      Vektor cut flaky CI reruns by 48%
                    </span>{" "}
                    (<span className="underline text-[var(--cobalt-600)]">tracepilot.dev/case/vektor</span>
                    ). Want a 90-second sandbox run against your public repository?
                  </p>
                  <p className="text-[var(--ink-secondary)]">Best, Alex</p>
                </div>

                {/* Buyer Reply */}
                <div className="mt-3 rounded-2xl bg-[var(--success-bg)]/65 border border-[var(--success-ink)]/20 p-4 text-xs sm:text-sm text-[var(--ink-primary)]">
                  <div className="flex items-center justify-between text-[11px] font-semibold text-[var(--success-ink)] mb-1">
                    <span>Maya Kim • Primary Inbox</span>
                    <span>Today, 11:18 AM</span>
                  </div>
                  <p>
                    “Hey Alex, test flake rate jumped right after launch. Happy to try a sandbox run
                    on Thursday afternoon if you send the link.”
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
      <section className="bg-white text-[var(--ink-primary)] py-16 sm:py-24 border-b border-[var(--border-subtle)]">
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
                  Drop docs or a voice memo
                </h3>
                <div className="mt-4 space-y-2.5">
                  <div className="ml-auto max-w-[92%] imessage-blue text-white rounded-2xl rounded-br-sm px-3.5 py-2.5 text-xs shadow-xs">
                    <div className="flex items-center gap-2 font-medium">
                      <FileText className="w-3.5 h-3.5 shrink-0" />
                      <span>TracePilot_OnePager.pdf</span>
                    </div>
                    <div className="text-[10px] text-white/85 mt-0.5">240 KB • PDF Attachment</div>
                  </div>
                  <VoiceMemoCard
                    durationSeconds={14}
                    transcription="“Target Series A eng leaders, lead with the 48% metric.”"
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
                  8:00 AM Signal Drop
                </h3>
                <div className="mt-4 space-y-2">
                  <div className="mr-auto max-w-[95%] bg-white border border-[var(--border-subtle)] text-[var(--ink-primary)] rounded-2xl rounded-bl-sm px-3.5 py-2.5 text-xs shadow-2xs">
                    <div className="font-semibold">Northstar Dev (Launch) • 93% match</div>
                    <div className="text-[11px] text-[var(--ink-secondary)] mt-0.5">
                      Contact: Maya Kim (northstar.dev/team)
                    </div>
                    <div className="mt-2 bg-[var(--surface-stone)] rounded-xl p-2 text-[11px] border border-[var(--border-subtle)] leading-snug">
                      “Congrats on Northstar v2! We helped Vektor cut flaky reruns by 48%...”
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
                Verified buyer contacts only. Zero guessed addresses; public source URL on every
                account.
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
                    “Lead with the 90-second sandbox, never use buzzwords.”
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
                      Buyer Reply Detected: Northstar
                    </div>
                    <div className="text-[11px] text-[var(--ink-primary)]">
                      • Series A • 28 engineers • Launched v2 yesterday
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
                Follow-ups cancel automatically the instant you or the buyer replies.
              </p>
            </Card>
          </div>
        </div>
      </section>

      {/* Live CRM & Thread Visibility Showcase (Obsidian Pipeline CRM) */}
      <section
        id="crm-showcase"
        className="py-16 sm:py-24 border-b transition-colors bg-[var(--obsidian-950)] text-white border-white/10"
      >
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
            <div className="max-w-2xl">
              <Badge variant="darkLavender" className="px-3 py-1 uppercase tracking-[0.08em]">
                GTM Pipeline &amp; Signal CRM
              </Badge>
              <h2 className="font-editorial text-3xl sm:text-5xl mt-3 leading-[1.06] text-white">
                Every signal, decision-maker, and follow-up window in one CRM.
              </h2>
              <p className="mt-3 text-sm sm:text-base leading-relaxed text-slate-300">
                Approve drafts in Slack or iMessage, then inspect every company, buying trigger,
                full sent email thread, and Day +3/+7/+12 follow-up timing inside your live ledger.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Badge variant="darkSuccess">
                <Clock className="w-3 h-3" />
                Sent X days ago + Due now
              </Badge>
              <Badge variant="darkGold">Needs you: 1 due • Thread Viewer</Badge>
            </div>
          </div>

          <Card variant="obsidianElevated" className="mt-8 p-4 sm:p-6 overflow-hidden">
            <div className="overflow-x-auto">
              <table className="block md:table w-full md:min-w-[760px] text-xs sm:text-sm">
                <thead className="hidden md:table-header-group text-left text-[11px] font-semibold uppercase tracking-[0.06em] bg-[var(--obsidian-950)] text-slate-400">
                  <tr>
                    <th className="px-4 py-3 rounded-l-xl">Account &amp; Signal</th>
                    <th className="px-4 py-3">Decision-Maker</th>
                    <th className="px-4 py-3">Exact Email Sent</th>
                    <th className="px-4 py-3">Sent Timing</th>
                    <th className="px-4 py-3 rounded-r-xl">Follow-Up Status</th>
                  </tr>
                </thead>
                <tbody className="block md:table-row-group space-y-3 md:space-y-0">
                  {SHOWCASE_ROWS.map((row, idx) => {
                    const desktopCellBorder =
                      idx < SHOWCASE_ROWS.length - 1 ? "md:border-b md:border-white/10" : "";

                    return (
                      <tr
                        key={row.company}
                        onClick={(e) => {
                          const rowBtn = e.currentTarget.querySelector("button");
                          openShowcaseRow(row, rowBtn);
                        }}
                        className="block md:table-row rounded-2xl border p-4 md:p-0 md:border-0 md:rounded-none cursor-pointer transition border-white/10 bg-[var(--obsidian-950)]/65 md:bg-transparent hover:bg-white/[0.04]"
                      >
                        <td
                          className={`block md:table-cell px-0 pb-2 md:px-4 md:py-3.5 align-top ${desktopCellBorder}`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 md:block">
                            <div className="font-semibold text-white">{row.company}</div>
                            <Badge variant="darkLavender" className="md:mt-1 text-[10px]">
                              {row.signal}
                            </Badge>
                          </div>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top ${desktopCellBorder}`}
                        >
                          <div className="font-medium text-slate-100">{row.contact}</div>
                          <div className="text-xs break-all sm:break-normal text-slate-400">
                            {row.email}
                          </div>
                          <div className="text-[11px] mt-0.5 break-all sm:break-normal text-slate-400">
                            Source: {row.emailSource}
                          </div>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top md:max-w-[260px] ${desktopCellBorder}`}
                        >
                          <div className="font-medium break-words text-slate-100">{row.subject}</div>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              openShowcaseRow(row, e.currentTarget);
                            }}
                            className="mt-1 inline-flex items-center gap-1 text-xs font-semibold hover:underline cursor-pointer text-left text-[var(--cobalt-tint)]"
                          >
                            <Mail className="w-3 h-3 shrink-0" />
                            <span>Click to inspect full thread</span>
                          </button>
                        </td>
                        <td
                          className={`block md:table-cell px-0 py-1.5 md:px-4 md:py-3.5 align-top tabular-nums md:whitespace-nowrap ${desktopCellBorder}`}
                        >
                          <div className="flex items-center gap-2 md:block">
                            <span className="font-medium text-white">{row.sentAgo}</span>
                            <span className="text-[11px] text-slate-400">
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
                  Watch one workspace go from product docs to buyer replies.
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
                    {TIMELINE_SCENES[key].badge}
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>

            {(["immediately", "five_min", "week_one"] as TimelineKey[]).map((key) => {
              const tabScene = TIMELINE_SCENES[key];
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
                            "Verifying buyer source",
                            "Drafting signal-led note",
                            "Ready for 1-tap approval",
                          ]}
                        />
                      </div>
                      <div className="text-[11px] font-mono text-slate-400">
                        GTM Outreach Copilot • Product Marketing Workspace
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
              Every draft opens with a real observation from the buyer&apos;s launch, changelog, or
              product release, pairs it with up to 2 concrete Proof Cards, strips generic fluff, and
              signs off cleanly in your exact voice.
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
                    GTM OUTREACH COPILOT • PERSONAL GMAIL DRAFT
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">
                    To: maya@northstar.dev • Subj: Cut CI flake rate 48% after your launch
                  </div>
                </div>
                <Badge variant="success">Verified • 98 words</Badge>
              </div>

              <div className="relative z-10 space-y-3 text-sm leading-relaxed text-slate-100">
                <p>
                  Maya, congrats on the{" "}
                  <span className="bg-[var(--peach-highlight)]/20 text-[var(--peach-highlight)] px-1.5 py-0.5 rounded box-decoration-clone">
                    Northstar v2 launch
                  </span>{" "}
                  yesterday.
                </p>
                <p>
                  We helped{" "}
                  <span className="bg-[var(--cobalt-tint)]/20 text-[var(--cobalt-tint)] px-1.5 py-0.5 rounded box-decoration-clone">
                    Vektor cut flaky CI reruns by 48% (tracepilot.dev/case/vektor)
                  </span>{" "}
                  right after their v2 release.
                </p>
                <p>Want a 90-second sandbox run against your public repository?</p>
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
                blocking and buyer caps protect your domain.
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
              Why GTM teams switch from spreadsheets &amp; spam blasters.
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
                    GTM Outreach Copilot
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
                    "Contact spam protection",
                    "None",
                    "Thundering-herd blasts",
                    "14-day max 3 senders / buyer cap",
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
                desc: "Link your phone in seconds with a 6-digit code. Send voice memos & product docs right from Messages.",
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

      {/* Public Daily Startup Digest */}
      {publicDigest && publicDigest.items.length > 0 && (
        <section
          id="daily-digest"
          className="bg-[var(--surface-stone)] text-[var(--ink-primary)] py-16 sm:py-20 border-b border-[var(--border-subtle)]"
        >
          <div className="max-w-6xl mx-auto px-4 sm:px-6 space-y-6">
            <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-3">
              <div>
                <Badge variant="peach" className="px-3 py-1 uppercase tracking-[0.08em]">
                  Public Signal Digest • {publicDigest.date_label}
                </Badge>
                <h2 className="font-editorial text-3xl sm:text-4xl text-[var(--ink-primary)] mt-3 leading-[1.08]">
                  Funded &amp; Launching Accounts Today
                </h2>
                <p className="text-sm text-[var(--ink-secondary)] mt-2 max-w-2xl">
                  Freshly funded and launching teams updated daily. Sign in free to 1-click unlock
                  verified decision-maker contacts and review a personalized intro draft.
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
                        {item.founder_role ?? "Decision-Maker"} • {item.email_preview}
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

      {/* Pricing & Service Offerings (Pure GTM Tiers) */}
      <section id="pricing" className="bg-[var(--obsidian-950)] text-white py-20 sm:py-24 border-b border-white/10">
        <div className="max-w-6xl mx-auto px-4 sm:px-6">
          <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
            <div className="max-w-2xl">
              <Badge variant="darkLavender" className="px-3 py-1 uppercase tracking-[0.08em]">
                GTM &amp; Team Offerings
              </Badge>
              <h2 className="font-editorial text-3xl sm:text-5xl text-white mt-3 leading-[1.06]">
                Start free to inspect signal drafts. Scale outbound when you ship.
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
              <Badge variant="darkSuccess" className="px-3 py-1 text-xs">
                Self-serve: Free &amp; Launch Sprint
              </Badge>
              <Badge variant="darkGold" className="px-3 py-1 text-xs">
                GTM Growth: Full Outbound Suite
              </Badge>
            </div>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-3 gap-5">
            {/* FREE */}
            <Card variant="obsidian" hoverLift className="p-6 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-white">Free</div>
                  <Badge variant="darkLavender">Starter</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$0</span>
                  <span className="text-xs text-slate-400">/ forever</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-slate-300">
                  0 Gmail sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Daily signal matches &amp; verified buyer names</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>1 copy-paste personalized draft/day</span>
                  </li>
                </ul>
              </div>
              <Button
                type="button"
                variant="outlineDark"
                size="md"
                onClick={focusSignIn}
                className="mt-6 w-full text-xs"
              >
                Start Free
              </Button>
            </Card>

            {/* WEEKLY_SPRINT */}
            <Card variant="obsidian" hoverLift className="p-6 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-semibold text-white">Launch Sprint</div>
                  <Badge variant="darkLavender">Self-Serve</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$7</span>
                  <span className="text-xs text-slate-400">/ week</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[var(--cobalt-tint)]">
                  10 sends/day • 1 workspace
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>10 buyer emails/day via your real Gmail</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Day +3 / +7 / +12 follow-ups &amp; voice note edits</span>
                  </li>
                </ul>
              </div>
              <Button
                type="button"
                variant="outlineDark"
                size="md"
                onClick={focusSignIn}
                className="mt-6 w-full text-xs"
              >
                Start Launch Sprint
              </Button>
            </Card>

            {/* GROWTH */}
            <Card
              variant="obsidianElevated"
              hoverLift
              className="relative overflow-hidden p-6 flex flex-col justify-between border-[var(--cobalt-500)]/70 ring-1 ring-[var(--cobalt-500)]/35 shadow-xl"
            >
              <Spotlight size={220} />
              <BorderTrail size={72} />
              <div className="relative z-10">
                <div className="flex items-start justify-between gap-2">
                  <div className="text-sm font-semibold text-white">GTM Growth</div>
                  <Badge variant="darkGold">Best for GTM</Badge>
                </div>
                <div className="mt-2 flex items-baseline gap-1">
                  <span className="text-3xl font-bold text-white tabular-nums">$39</span>
                  <span className="text-xs text-slate-400">/ month</span>
                </div>
                <div className="mt-2 text-xs font-semibold text-[var(--cobalt-tint)]">
                  30 sends/day • 5 workspaces
                </div>
                <ul className="mt-4 space-y-2 text-xs text-slate-300">
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Playbook A/B reply rate analytics</span>
                  </li>
                  <li className="flex items-start gap-1.5">
                    <Check className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                    <span>Buying-signal feeds &amp; multi-campaign workspaces</span>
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
                Choose GTM Growth
              </Button>
            </Card>
          </div>

          {/* Offering Capabilities Summary */}
          <Card variant="obsidian" className="mt-8 p-5 sm:p-6">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-4 border-b border-white/10">
              <div className="text-sm font-semibold text-white">
                Included Service Level Breakdown
              </div>
              <div className="text-xs text-slate-300">
                Every paid tier includes 14-day warm-up protection, bounce recovery, and Needs You triage.
              </div>
            </div>
            <div className="mt-4 grid grid-cols-1 sm:grid-cols-3 gap-4 text-xs">
              <div>
                <div className="font-semibold text-white">Free ($0)</div>
                <p className="mt-1 text-slate-400">
                  Inspect daily buying signals, verified decision-maker URLs, and 1 copy-paste draft.
                </p>
              </div>
              <div>
                <div className="font-semibold text-white">Launch Sprint ($7/wk)</div>
                <p className="mt-1 text-slate-400">
                  10 Gmail sends/day, Day +3/+7/+12 follow-ups, voice edits, and 60s Reply Prep Briefs.
                </p>
              </div>
              <div>
                <div className="font-semibold text-[var(--gold-accent)]">GTM Growth ($39/mo)</div>
                <p className="mt-1 text-slate-300">
                  30 sends/day, 5 campaign workspaces, buying-signal feeds, and Playbook A/B analytics.
                </p>
              </div>
            </div>
          </Card>
        </div>
      </section>

      {/* FAQ Radix Accordion */}
      <section
        id="faq"
        className="bg-[var(--surface-stone)] text-[var(--ink-primary)] py-16 sm:py-24 border-b border-[var(--border-subtle)]"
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
              <span className="font-semibold text-white">GTM Outreach Copilot</span>
            </div>
            <p className="mt-3 text-xs text-slate-400 leading-relaxed">
              Signal-triggered B2B outreach for product launches and GTM teams. Private workspace
              isolation, encrypted Gmail access, and human approval before every send.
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
          <span>GTM Outreach Copilot • Human-approved outreach from your own Gmail</span>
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
            className="h-[100dvh] w-full max-w-2xl shadow-2xl border-l flex flex-col overflow-hidden bg-[var(--obsidian-950)] text-white border-white/15"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Modal Header */}
            <div className="px-4 sm:px-6 py-4 sm:py-5 border-b flex items-start justify-between gap-4 bg-[var(--obsidian-900)] border-white/10">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h3
                    id="showcase-thread-dialog-title"
                    className="text-lg sm:text-xl font-semibold font-display truncate text-white"
                  >
                    {selectedShowcaseRow.company}
                  </h3>
                  <Badge variant={selectedShowcaseRow.fupVariant}>
                    {selectedShowcaseRow.fup}
                  </Badge>
                  <Badge variant="darkLavender">{selectedShowcaseRow.signal}</Badge>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-slate-300">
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
                className="p-2 rounded-xl border transition cursor-pointer shrink-0 border-white/15 bg-[var(--obsidian-850)] text-slate-300 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Modal Body */}
            <div className="flex-1 overflow-y-auto overscroll-contain p-4 sm:p-6 pb-[max(1.5rem,env(safe-area-inset-bottom))] space-y-5">
              <Card variant="obsidian" className="p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-semibold uppercase tracking-[0.06em] text-[var(--cobalt-tint)]">
                    Match Rationale &amp; Verified Source
                  </span>
                  <Badge variant="darkSuccess" className="tabular-nums">
                    {selectedShowcaseRow.matchScore}% fit
                  </Badge>
                </div>
                <p className="text-sm leading-relaxed text-slate-200">
                  {selectedShowcaseRow.matchReason}
                </p>
                <div className="inline-flex items-center gap-1 text-xs font-medium text-[var(--cobalt-tint)]">
                  <ExternalLink className="w-3 h-3" />
                  <span>Verified source: {selectedShowcaseRow.emailSource}</span>
                </div>
              </Card>

              <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h4 className="text-xs font-semibold uppercase tracking-[0.06em] text-slate-400">
                    Full Thread Preview ({selectedShowcaseRow.messages.length} messages)
                  </h4>
                  <Badge variant="darkGold">Sample CRM Thread</Badge>
                </div>

                {selectedShowcaseRow.messages.map((msg) => (
                  <Card
                    key={msg.id}
                    variant="obsidianElevated"
                    className={`p-4 sm:p-5 space-y-3 ${
                      msg.kind === "reply" ? "border-emerald-400/35" : ""
                    }`}
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-white/10">
                      <div className="min-w-0 flex-1 max-w-full">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge
                            variant={
                              msg.kind === "reply"
                                ? "darkSuccess"
                                : msg.kind === "queued"
                                  ? "darkGold"
                                  : "darkLavender"
                            }
                            className="whitespace-normal text-left max-w-full"
                          >
                            {msg.stepLabel}
                          </Badge>
                          {msg.playbook && (
                            <Badge variant="darkLavender">{msg.playbook}</Badge>
                          )}
                        </div>
                        <div className="mt-2 text-sm font-semibold break-words text-white">
                          {msg.subject}
                        </div>
                        <div className="text-xs mt-0.5 break-words text-slate-400">
                          {msg.senderOrRecipient} • {msg.timingLabel}
                        </div>
                      </div>

                      <Button
                        type="button"
                        variant="outlineDark"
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
                          ? "bg-emerald-500/10 border-emerald-400/20 text-slate-100"
                          : "bg-[var(--obsidian-950)]/80 border-white/10 text-slate-200"
                      }`}
                    >
                      {msg.body}
                    </div>

                    {msg.proofPoints && msg.proofPoints.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                        <FileText className="w-3.5 h-3.5 text-[var(--cobalt-tint)]" />
                        <span>Proof cards referenced:</span>
                        {msg.proofPoints.map((pp) => (
                          <Badge key={pp} variant="darkLavender" className="font-mono text-[10px]">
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
            <div className="px-5 sm:px-6 py-4 border-t flex flex-wrap items-center justify-between gap-3 bg-[var(--obsidian-900)] border-white/10">
              <span className="text-xs text-slate-400">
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
                <span>Start with your own docs</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
