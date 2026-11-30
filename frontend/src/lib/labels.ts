import type { ChannelType, PlanTier, SeniorityLevel, WorkspaceMode } from "./types";

const PLAN_LABELS: Record<PlanTier, string> = {
  FREE: "Free",
  WEEKLY_SPRINT: "Weekly Sprint",
  JOB_PRO: "Job Seeker Pro",
  GROWTH: "Growth",
};

const CHANNEL_LABELS: Record<ChannelType, string> = {
  sendblue: "iMessage / RCS",
  slack: "Slack",
  telegram: "Telegram",
  whatsapp: "WhatsApp Business",
  rcs: "Branded RCS",
  web: "Web Console",
};

const SENIORITY_LABELS: Record<SeniorityLevel, string> = {
  intern: "Intern",
  new_grad: "New Grad",
  early_career: "Early Career (1-2 yrs)",
  mid: "Mid-Level (3-4 yrs)",
  senior: "Senior (5-7 yrs)",
  staff_plus: "Staff+ (8+ yrs)",
};

const SCOPE_LABELS: Record<string, string> = {
  "https://www.googleapis.com/auth/gmail.send": "Send emails",
  "https://www.googleapis.com/auth/gmail.readonly": "Read replies",
  "https://www.googleapis.com/auth/calendar.readonly": "Calendar availability",
  "gmail.send": "Send emails",
  "gmail.readonly": "Read replies",
  "calendar.readonly": "Calendar availability",
};

export function formatPlanName(tier: PlanTier): string {
  return PLAN_LABELS[tier] ?? tier;
}

export function formatChannelName(channel: ChannelType): string {
  return CHANNEL_LABELS[channel] ?? channel;
}

export function formatGmailScope(scope: string): string {
  if (SCOPE_LABELS[scope]) {
    return SCOPE_LABELS[scope];
  }
  const tail = scope.split("/").pop() ?? scope;
  return tail.replace(/[._]+/g, " ");
}

export function formatPlaybookTitle(slug: string): string {
  return slug
    .split("_")
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

const ONBOARDING_FIELD_LABELS: Record<string, string> = {
  target_roles_or_icp: "Target roles or personas",
  active_links: "Proof links",
  resume_or_summary: "Resume or summary",
  locations_or_exclusions: "Locations or exclusions",
  sign_off: "Email sign-off",
};

const MARKETING_ONBOARDING_FIELD_LABELS: Record<string, string> = {
  target_roles_or_icp: "Ideal customer personas",
  active_links: "Product links & docs",
  resume_or_summary: "Value proposition or deck",
  locations_or_exclusions: "Target regions or exclusions",
  sign_off: "Email sign-off",
};

export function formatSeniorityLevel(level: SeniorityLevel | null | undefined): string {
  if (!level) return "Not specified";
  return SENIORITY_LABELS[level] ?? level;
}

export function formatOnboardingField(field: string, mode?: WorkspaceMode): string {
  if (mode === "PRODUCT_MARKETING" && MARKETING_ONBOARDING_FIELD_LABELS[field]) {
    return MARKETING_ONBOARDING_FIELD_LABELS[field];
  }
  return ONBOARDING_FIELD_LABELS[field] ?? formatPlaybookTitle(field);
}
