export type WorkspaceMode = "JOB_HUNT" | "PRODUCT_MARKETING";
export type PlanTier = "FREE" | "WEEKLY_SPRINT" | "JOB_PRO" | "GROWTH";
export type ChannelType = "slack" | "telegram" | "sendblue" | "whatsapp" | "rcs" | "web";
export type SeniorityLevel =
  | "intern"
  | "new_grad"
  | "early_career"
  | "mid"
  | "senior"
  | "staff_plus";

export interface UserSummary {
  id: string;
  email: string | null;
  full_name: string | null;
  plan_tier: PlanTier;
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  mode: WorkspaceMode;
  timezone: string;
  daily_cap: number;
  warmup_enabled: boolean;
  warmup_started_at: string | null;
}

export interface GmailStatus {
  connected: boolean;
  account_email: string | null;
  scopes: string[];
  has_calendar_scope: boolean;
}

export interface WarmupStatus {
  plan_tier: PlanTier;
  warmup_enabled: boolean;
  warmup_day: number;
  warmup_cap: number;
  plan_cap: number;
  workspace_daily_cap: number;
  effective_daily_limit: number;
  sent_today: number;
  queued_today: number;
  remaining_today: number;
  local_date: string;
}

export interface UserProfile {
  full_name: string | null;
  headline: string | null;
  workspace_mode: WorkspaceMode;
  years_of_experience?: number | null;
  seniority_level?: SeniorityLevel | null;
  target_roles: string[];
  preferred_locations: string[];
  excluded_companies: string[];
  excluded_industries: string[];
  active_links: Record<string, string>;
  resume_summary: string | null;
  value_proposition: string | null;
  sign_off: string | null;
  daily_cap: number;
  timezone: string;
  active_email_type_slug: string;
  followup_auto_send: boolean;
  writing_rules: Record<string, string>;
}

export interface ResumeMetadata {
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  uploaded_at: string;
}

export interface OnboardingAssessment {
  workspace_mode?: WorkspaceMode;
  is_complete: boolean;
  completed_fields?: string[];
  missing_fields: string[];
  completion_ratio?: number;
  next_prompt?: string | null;
  prompt_message?: string | null;
}

export interface ImpersonationStatus {
  active: boolean;
  impersonated_by: string | null;
  mode: "READ_ONLY" | "ELEVATED" | null;
}

export interface DashboardOverview {
  user: UserSummary;
  workspace: WorkspaceSummary;
  gmail: GmailStatus;
  warmup: WarmupStatus;
  profile: UserProfile;
  proof_count: number;
  resume: ResumeMetadata | null;
  onboarding: OnboardingAssessment;
  preferred_channel: ChannelType;
  connected_channels: Record<string, string>;
  impersonation?: ImpersonationStatus;
}

export interface ProofCard {
  proof_id: string;
  source_url: string;
  category: string;
  headline: string;
  concrete_details: string;
  tags: string[];
  last_crawled_at: string;
}

export interface EmailTypeConfig {
  slug: string;
  name: string;
  description: string;
  max_words: number;
  tone: string;
  structure: string[];
  highlight_targets: string[];
}

export interface LedgerRow {
  lead_id: string;
  thread_id: string | null;
  startup_id: string;
  company_name: string;
  domain: string;
  website_url: string;
  contact_name: string | null;
  contact_role?: string | null;
  contact_email: string | null;
  email_source: string | null;
  signal_source?: string | null;
  signal_url?: string | null;
  funding_summary?: string | null;
  lead_status: string;
  thread_status: string | null;
  email_type_slug?: string | null;
  subject: string | null;
  followup_step: number;
  next_followup_at: string | null;
  ooo_return_date?: string | null;
  sent_at: string | null;
  latest_sent_at?: string | null;
  sent_emails_count?: number;
  updated_at: string;
  match_score: number;
  match_reason: string;
}

export interface SentEmailRecord {
  id: string;
  sequence_step: number;
  recipient_email: string;
  email_type_slug: string | null;
  subject: string;
  plain_body: string;
  proof_points_used: string[];
  has_resume_attachment: boolean;
  sent_at: string;
}

export interface ThreadDetailResponse {
  thread_id: string;
  lead_id: string;
  startup_id: string;
  company_name: string;
  domain: string;
  website_url: string;
  signal_source: string | null;
  signal_url: string | null;
  funding_summary: string | null;
  contact_name: string | null;
  contact_role: string | null;
  contact_email: string;
  email_source: string | null;
  status: string;
  email_type_slug: string | null;
  subject: string;
  followup_step: number;
  next_followup_at: string | null;
  ooo_return_date: string | null;
  match_score: number;
  match_reason: string;
  proof_points_used: string[];
  sent_emails: SentEmailRecord[];
}

export interface PlaybookAnalyticsRow {
  slug: string;
  name: string;
  sent_count: number;
  reply_count: number;
  reply_rate_pct: number;
}

export interface DashboardAnalyticsSummary {
  total_leads: number;
  draft_ready_count: number;
  retrying_contact_count: number;
  sent_count: number;
  active_threads: number;
  followups_due_count?: number;
  replied_count: number;
  user_handling_count: number;
  ooo_paused_count: number;
  bounced_count: number;
  completed_count: number;
  reply_rate_pct: number;
  playbook_breakdown?: PlaybookAnalyticsRow[];
}

export interface LedgerResponse {
  rows: LedgerRow[];
  analytics: DashboardAnalyticsSummary;
  warmup: WarmupStatus;
}

export interface ChannelOptionStatus {
  channel: ChannelType;
  label: string;
  region_note: string;
  cost_note: string;
  status: string;
  connected: boolean;
  is_preferred: boolean;
  detail: string | null;
  recommended: boolean;
}

export interface SendblueVerifyChallenge {
  code: string;
  dedicated_number: string;
  sms_uri: string | null;
  expires_in_seconds: number;
  instructions: string;
}

export interface TelegramVerifyChallenge {
  code: string;
  command: string;
  deep_link: string | null;
  expires_in_seconds: number;
}

export interface WhatsAppVerifyChallenge {
  code: string;
  business_number: string;
  deep_link: string | null;
  expires_in_seconds: number;
  instructions: string;
}

export interface RCSVerifyChallenge {
  code: string;
  brand_name: string;
  agent_id: string;
  expires_in_seconds: number;
  instructions: string;
}

export interface PublicDigestStartup {
  startup_id: string;
  company_name: string;
  domain: string;
  website_url: string;
  funding_summary: string | null;
  funding_stage: string | null;
  signal_source: string | null;
  signal_url: string | null;
  location: string | null;
  target_roles: string[];
  remote_ok: boolean | null;
  founder_blurred_name: string;
  founder_role: string | null;
  email_preview: string;
  unlocked: boolean;
  contact_name: string | null;
  contact_email: string | null;
  email_source: string | null;
  discovered_at: string;
}

export interface PublicDigestResponse {
  date_label: string;
  total_count: number;
  items: PublicDigestStartup[];
}

export interface UnlockedStartupContact {
  startup_id: string;
  company_name: string;
  domain: string;
  unlocked: boolean;
  contact_name: string | null;
  contact_role: string | null;
  contact_email: string | null;
  email_source: string | null;
  lead_id: string | null;
  lead_status: string | null;
}

export interface ReferralRedemptionItem {
  referral_code: string;
  bonus_days_earned: number;
  status: string;
  redeemed_at: string;
}

export interface ReferralInfoResponse {
  referral_code: string;
  referral_url: string;
  bonus_days_balance: number;
  referrer_bonus_days: number;
  referee_bonus_days: number;
  affiliate_commission_pct: number;
  referrals_count: number;
  has_redeemed_referral: boolean;
  recent_referrals: ReferralRedemptionItem[];
}

export interface ReferralRedeemResult {
  status: string;
  referral_code: string;
  referee_bonus_days: number;
  referrer_bonus_days: number;
  bonus_days_balance: number;
}

export interface PublicReferralOffer {
  code: string;
  valid: boolean;
  referee_bonus_days: number;
  referrer_bonus_days: number;
  headline: string;
}

export interface ReplyReceiptCard {
  headline: string;
  emails_sent: number;
  replies_received: number;
  reply_rate_pct: number;
  window_days: number;
  workspace_mode: WorkspaceMode;
  top_playbook_name: string | null;
  generated_at: string;
  share_text: string;
}

export interface ReplyReceiptResponse {
  receipt: ReplyReceiptCard;
  card_svg_path: string;
}

export interface PlanEntitlement {
  tier: PlanTier;
  name: string;
  price_display: string;
  billing_interval: string;
  daily_send_limit: number;
  max_workspaces: number;
  gmail_send_enabled: boolean;
  followups_enabled: boolean;
  custom_playbooks_enabled: boolean;
  reply_prep_enabled: boolean;
  ab_analytics_enabled: boolean;
  slack_enabled: boolean;
  sendblue_enabled: boolean;
  features: string[];
}

export interface BillingSubscriptionRecord {
  user_id: string;
  provider: "dodo" | "paddle";
  customer_id: string | null;
  subscription_id: string | null;
  plan_tier: PlanTier;
  status: string;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
}

export interface BillingSummaryResponse {
  current_entitlement: PlanEntitlement;
  subscription: BillingSubscriptionRecord | null;
  plans: PlanEntitlement[];
}

export interface VerifyAuthResponse {
  access_token: string;
  token_type: string;
  expires_at: number;
  created_account: boolean;
  user: UserSummary;
  workspace: {
    id: string;
    name: string;
    mode: WorkspaceMode;
  };
}
