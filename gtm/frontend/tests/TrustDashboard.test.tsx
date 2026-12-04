import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TrustDashboard } from "@/components/TrustDashboard";
import { ApiError, apiClient } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  apiClient: {
    apiBaseUrl: "http://localhost:8001",
    requestMagicLink: vi.fn(),
    verifyMagicCode: vi.fn(),
    logout: vi.fn().mockResolvedValue({ status: "logged_out" }),
    getOverview: vi.fn(),
    updateWorkspace: vi.fn(),
    updateProfile: vi.fn(),
    ingestLink: vi.fn(),
    listProofCards: vi.fn(),
    deleteProofCard: vi.fn(),
    uploadResume: vi.fn(),
    getGmailAuthorizeUrl: vi.fn(),
    revokeGmail: vi.fn(),
    listPlaybooks: vi.fn(),
    savePlaybook: vi.fn(),
    deletePlaybook: vi.fn(),
    getLedger: vi.fn(),
    getLedgerThread: vi.fn(),
    completeLedgerThread: vi.fn(),
    getChannels: vi.fn(),
    selectChannel: vi.fn(),
    issueSendblueVerifyCode: vi.fn(),
    issueTelegramVerifyCode: vi.fn(),
    issueWhatsAppVerifyCode: vi.fn(),
    issueRCSVerifyCode: vi.fn(),
    getSlackInstallUrl: vi.fn(),
    getBilling: vi.fn(),
    createCheckout: vi.fn(),
    getPublicDigest: vi.fn(),
    unlockDigestStartup: vi.fn(),
    getReferrals: vi.fn(),
    getPublicReferralOffer: vi.fn(),
    redeemReferral: vi.fn(),
    getReplyReceipt: vi.fn(),
    getReplyReceiptSvgUrl: vi.fn().mockReturnValue("http://localhost:8001/api/v1/growth/reply-receipt/card.svg"),
  },
}));

const mockOverview = {
  user: { id: "u1", email: "alice@tracepilot.dev", full_name: "Alice", plan_tier: "WEEKLY_SPRINT" as const },
  workspace: {
    id: "w1",
    name: "Default",
    mode: "PRODUCT_MARKETING" as const,
    timezone: "America/New_York",
    daily_cap: 10,
    warmup_enabled: true,
    warmup_started_at: null,
  },
  gmail: {
    connected: true,
    account_email: "alice@gmail.com",
    scopes: ["https://www.googleapis.com/auth/gmail.send"],
    has_calendar_scope: false,
  },
  warmup: {
    plan_tier: "WEEKLY_SPRINT" as const,
    warmup_enabled: true,
    warmup_day: 2,
    warmup_cap: 3,
    plan_cap: 10,
    workspace_daily_cap: 10,
    effective_daily_limit: 3,
    sent_today: 1,
    queued_today: 0,
    remaining_today: 2,
    local_date: "2026-11-29",
  },
  profile: {
    full_name: "Alice",
    headline: null,
    workspace_mode: "PRODUCT_MARKETING" as const,
    target_roles: ["Head of Engineering", "VP Product"],
    years_of_experience: null,
    seniority_level: null,
    preferred_locations: ["San Francisco", "Remote"],
    excluded_companies: [],
    excluded_industries: [],
    active_links: { docs: "https://tracepilot.dev/docs" },
    resume_summary: null,
    value_proposition: "Cut CI flake rate 48% with zero runner edits",
    sign_off: "Best,\nAlice",
    daily_cap: 10,
    timezone: "America/New_York",
    active_email_type_slug: "product_beta_invite",
    followup_auto_send: false,
    writing_rules: {},
  },
  proof_count: 1,
  resume: null,
  onboarding: { is_complete: true, missing_fields: [], prompt_message: null },
  preferred_channel: "slack" as const,
  connected_channels: { slack: "T_1" },
};

describe("TrustDashboard (Product Marketing Frontend)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
    vi.mocked(apiClient.getOverview).mockResolvedValue(mockOverview);
    vi.mocked(apiClient.listProofCards).mockResolvedValue({
      proof_cards: [
        {
          proof_id: "p1",
          source_url: "https://tracepilot.dev/case/vektor",
          category: "case_study",
          headline: "Cut CI flake rate 48%",
          concrete_details: "Vektor benchmark after v2 launch",
          tags: ["ci", "devtools"],
          last_crawled_at: "2026-11-29T00:00:00Z",
        },
      ],
    });
    vi.mocked(apiClient.listPlaybooks).mockResolvedValue({
      active_slug: "product_beta_invite",
      playbooks: [
        {
          slug: "product_beta_invite",
          name: "Product Beta Invite",
          description: "Buying-signal hook + customer outcome proof",
          max_words: 120,
          tone: "direct",
          structure: ["buying_signal_hook", "case_study_proof"],
          highlight_targets: ["metric"],
        },
      ],
    });
    vi.mocked(apiClient.getLedger).mockResolvedValue({
      rows: [
        {
          lead_id: "l1",
          thread_id: "t1",
          startup_id: "s1",
          company_name: "Northstar Dev",
          domain: "northstar.dev",
          website_url: "https://northstar.dev",
          contact_name: "Maya Kim",
          contact_email: "maya@northstar.dev",
          email_source: "https://northstar.dev/team",
          lead_status: "SENT",
          thread_status: "REPLIED",
          email_type_slug: "product_beta_invite",
          subject: "Cut CI flake rate 48%",
          followup_step: 1,
          next_followup_at: null,
          sent_at: "2026-11-29T09:00:00Z",
          updated_at: "2026-11-29T10:00:00Z",
          match_score: 0.94,
          match_reason: "Product Hunt v2 launch signal",
        },
      ],
      analytics: {
        total_leads: 1,
        draft_ready_count: 0,
        retrying_contact_count: 0,
        sent_count: 1,
        active_threads: 0,
        replied_count: 1,
        user_handling_count: 0,
        ooo_paused_count: 0,
        bounced_count: 0,
        completed_count: 0,
        reply_rate_pct: 100.0,
        playbook_breakdown: [
          {
            slug: "product_beta_invite",
            name: "Product Beta Invite",
            sent_count: 1,
            reply_count: 1,
            reply_rate_pct: 100.0,
          },
        ],
      },
      warmup: mockOverview.warmup,
    });
    vi.mocked(apiClient.getPublicDigest).mockResolvedValue({
      date_label: "2026-11-30",
      total_count: 1,
      items: [
        {
          startup_id: "s_dig_1",
          company_name: "NovaInfra",
          domain: "novainfra.ai",
          website_url: "https://novainfra.ai",
          funding_summary: "$4M Seed",
          funding_stage: "Seed",
          signal_source: "YC",
          signal_url: "https://novainfra.ai",
          location: "San Francisco",
          target_roles: ["Head of Engineering"],
          remote_ok: true,
          founder_blurred_name: "J*** D**",
          founder_role: "CEO",
          email_preview: "j***@novainfra.ai",
          unlocked: false,
          contact_name: null,
          contact_email: null,
          email_source: null,
          discovered_at: "2026-11-30T08:00:00Z",
        },
      ],
    });
    vi.mocked(apiClient.unlockDigestStartup).mockResolvedValue({
      startup_id: "s_dig_1",
      company_name: "NovaInfra",
      domain: "novainfra.ai",
      unlocked: true,
      contact_name: "Jane Doe",
      contact_role: "CEO",
      contact_email: "jane@novainfra.ai",
      email_source: "https://novainfra.ai",
      lead_id: "l_dig_1",
      lead_status: "DRAFT_READY",
    });
    vi.mocked(apiClient.getReferrals).mockResolvedValue({
      referral_code: "ALICE2026",
      referral_url: "https://gtm.example.com/?ref=ALICE2026",
      bonus_days_balance: 14,
      referrer_bonus_days: 14,
      referee_bonus_days: 14,
      affiliate_commission_pct: 25,
      referrals_count: 1,
      has_redeemed_referral: false,
      recent_referrals: [
        {
          referral_code: "ALICE2026",
          bonus_days_earned: 14,
          status: "GRANTED",
          redeemed_at: "2026-11-29T12:00:00Z",
        },
      ],
    });
    vi.mocked(apiClient.redeemReferral).mockResolvedValue({
      status: "redeemed",
      referral_code: "ALICE2026",
      referee_bonus_days: 14,
      referrer_bonus_days: 14,
      bonus_days_balance: 28,
    });
    vi.mocked(apiClient.getReplyReceipt).mockResolvedValue({
      receipt: {
        headline: "12 emails sent -> 3 buyer replies in 4 days",
        emails_sent: 12,
        replies_received: 3,
        reply_rate_pct: 25.0,
        window_days: 4,
        workspace_mode: "PRODUCT_MARKETING",
        top_playbook_name: "Product Beta Invite",
        generated_at: "2026-11-30T10:00:00Z",
        share_text: "12 emails sent -> 3 buyer replies in 4 days",
      },
      card_svg_path: "/api/v1/growth/reply-receipt/card.svg",
    });
    vi.mocked(apiClient.issueWhatsAppVerifyCode).mockResolvedValue({
      code: "777888",
      business_number: "+15550001111",
      deep_link: "https://wa.me/15550001111?text=Verify%20777888",
      expires_in_seconds: 600,
      instructions: "Text Verify 777888 on WhatsApp.",
    });
    vi.mocked(apiClient.issueRCSVerifyCode).mockResolvedValue({
      code: "444555",
      brand_name: "GTMOutreachCopilot",
      agent_id: "rcs_agent_1",
      expires_in_seconds: 600,
      instructions: "Reply Verify 444555 via Carrier RCS.",
    });
    vi.mocked(apiClient.getChannels).mockResolvedValue({
      preferred_channel: "slack",
      channels: [
        {
          channel: "slack",
          label: "Slack Copilot",
          region_note: "US & Europe B2B / Tech",
          cost_note: "$0 API cost",
          status: "connected",
          connected: true,
          is_preferred: true,
          detail: "T_1",
          recommended: true,
        },
        {
          channel: "sendblue",
          label: "iMessage / RCS",
          region_note: "US Native Texting",
          cost_note: "6-digit text verification",
          status: "ready",
          connected: false,
          is_preferred: false,
          detail: "+15551234567",
          recommended: true,
        },
      ],
    });
    vi.mocked(apiClient.getBilling).mockResolvedValue({
      current_entitlement: {
        tier: "WEEKLY_SPRINT",
        name: "Launch Sprint",
        price_display: "$7",
        billing_interval: "week",
        daily_send_limit: 10,
        max_workspaces: 1,
        gmail_send_enabled: true,
        followups_enabled: true,
        custom_playbooks_enabled: true,
        reply_prep_enabled: true,
        ab_analytics_enabled: false,
        slack_enabled: true,
        sendblue_enabled: true,
        features: ["10 sends/day"],
      },
      subscription: null,
      plans: [
        {
          tier: "FREE",
          name: "Free",
          price_display: "$0",
          billing_interval: "forever",
          daily_send_limit: 0,
          max_workspaces: 1,
          gmail_send_enabled: false,
          followups_enabled: false,
          custom_playbooks_enabled: false,
          reply_prep_enabled: false,
          ab_analytics_enabled: false,
          slack_enabled: true,
          sendblue_enabled: false,
          features: ["Daily signal matches"],
        },
        {
          tier: "WEEKLY_SPRINT",
          name: "Launch Sprint",
          price_display: "$7",
          billing_interval: "week",
          daily_send_limit: 10,
          max_workspaces: 1,
          gmail_send_enabled: true,
          followups_enabled: true,
          custom_playbooks_enabled: true,
          reply_prep_enabled: true,
          ab_analytics_enabled: false,
          slack_enabled: true,
          sendblue_enabled: true,
          features: ["10 sends/day"],
        },
        {
          tier: "GROWTH",
          name: "GTM Growth",
          price_display: "$39",
          billing_interval: "month",
          daily_send_limit: 30,
          max_workspaces: 5,
          gmail_send_enabled: true,
          followups_enabled: true,
          custom_playbooks_enabled: true,
          reply_prep_enabled: true,
          ab_analytics_enabled: true,
          slack_enabled: true,
          sendblue_enabled: true,
          features: ["30 sends/day"],
        },
      ],
    });
  });

  it("authenticates via magic-link code and drives GTM setup, playbooks, ledger, Sendblue Verify, and billing", async () => {
    vi.mocked(apiClient.requestMagicLink).mockResolvedValue({
      status: "sent",
      expires_in_seconds: 900,
      dev_code: "654321",
    });
    vi.mocked(apiClient.verifyMagicCode).mockResolvedValue({
      access_token: "tok_abc",
      token_type: "bearer",
      expires_at: 9999999999,
      created_account: true,
      user: mockOverview.user,
      workspace: { id: "w1", name: "Default", mode: "PRODUCT_MARKETING" },
    });
    vi.mocked(apiClient.updateProfile).mockResolvedValue({ profile: mockOverview.profile });
    vi.mocked(apiClient.updateWorkspace).mockResolvedValue({ workspace: mockOverview.workspace });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "product_beta_invite",
        name: "Product Beta Invite",
        description: "Buying-signal hook + customer outcome proof",
        max_words: 95,
        tone: "direct",
        structure: ["buying_signal_hook"],
        highlight_targets: ["metric"],
      },
    });
    vi.mocked(apiClient.issueSendblueVerifyCode).mockResolvedValue({
      code: "K9M4P2",
      dedicated_number: "+15551234567",
      sms_uri: "sms:+15551234567?&body=K9M4P2",
      expires_in_seconds: 900,
      instructions: "Text K9M4P2 to +15551234567",
    });
    vi.mocked(apiClient.createCheckout).mockResolvedValue({
      checkout_url: "https://checkout.dodopayments.com/chk_growth",
      session_id: "chk_growth",
    });

    render(<TrustDashboard />);

    fireEvent.change(screen.getByLabelText(/Work or Personal Email/i), {
      target: { value: "alice@tracepilot.dev" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Continue with Magic Code/i }));

    await waitFor(() => screen.getByRole("button", { name: /Verify & Enter Workspace/i }));
    fireEvent.click(screen.getByRole("button", { name: /Verify & Enter Workspace/i }));

    await waitFor(() => screen.getByText(/Gmail Connection/i));
    expect(screen.getByText(/Buying-Signal Radar/i)).toBeInTheDocument();
    expect(screen.getByText(/Cut CI flake rate 48%/i)).toBeInTheDocument();
    expect(screen.getByText("Launch Sprint")).toBeInTheDocument();
    expect(screen.getByText("Send emails")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Job Hunt$/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Years of Experience/i)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b(WEEKLY_SPRINT|JOB_PRO|OAuth|SENDBLUE)\b/);
    expect(document.body.textContent).not.toContain("googleapis.com/auth");

    // Save Value Proposition update
    fireEvent.change(screen.getByLabelText(/Product Value Proposition/i), {
      target: { value: "Slash flaky CI by 48% in 90 seconds" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save Targeting & Sign-Off/i }));
    await waitFor(() =>
      expect(apiClient.updateProfile).toHaveBeenCalledWith(
        "tok_abc",
        expect.objectContaining({
          value_proposition: "Slash flaky CI by 48% in 90 seconds",
        })
      )
    );

    // Playbooks tab
    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    fireEvent.click(screen.getByRole("button", { name: /Save Playbook/i }));
    await waitFor(() => expect(apiClient.savePlaybook).toHaveBeenCalled());

    // Ledger & Analytics tab
    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    expect(screen.getByText(/GTM Pipeline & Outreach CRM/i)).toBeInTheDocument();
    expect(screen.getByText("Northstar Dev")).toBeInTheDocument();
    expect(screen.getAllByText("100%").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Playbook A/B Reply Analytics")).toBeInTheDocument();

    // Daily Copilot Channel -> iMessage verification code
    fireEvent.click(screen.getByRole("button", { name: "Daily Copilot Channel" }));
    fireEvent.click(screen.getByRole("button", { name: /Get iMessage verification code/i }));
    await waitFor(() => expect(screen.getByText("K9M4P2")).toBeInTheDocument());

    // Plan & Billing tab -> checkout for GROWTH (and no Job Seeker Pro)
    fireEvent.click(screen.getByRole("button", { name: "Plan & Billing" }));
    expect(screen.queryByText(/Job Seeker Pro/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Best for GTM/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Upgrade to GTM Growth/i }));
    await waitFor(() =>
      expect(apiClient.createCheckout).toHaveBeenCalledWith("tok_abc", "GROWTH", "dodo")
    );
  });

  it("supports custom playbook deletion and product deck PDF upload", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_saved");
    vi.mocked(apiClient.listPlaybooks).mockResolvedValue({
      active_slug: "custom_signal_pitch",
      playbooks: [
        {
          slug: "product_beta_invite",
          name: "Product Beta Invite",
          description: "Buying-signal hook + customer outcome proof",
          max_words: 120,
          tone: "direct",
          structure: ["buying_signal_hook"],
          highlight_targets: ["metric"],
        },
        {
          slug: "custom_signal_pitch",
          name: "Custom Signal Pitch",
          description: "Short signal pitch",
          max_words: 85,
          tone: "direct",
          structure: ["hook"],
          highlight_targets: ["metric"],
        },
      ],
    });
    vi.mocked(apiClient.deletePlaybook).mockResolvedValue({ status: "deleted" });
    vi.mocked(apiClient.uploadResume).mockResolvedValue({
      status: "uploaded",
      resume: {
        filename: "deck.pdf",
        content_type: "application/pdf",
        size_bytes: 2048,
        sha256: "abc",
        uploaded_at: "2026-11-29T00:00:00Z",
      },
      extracted_chars: 512,
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText(/Gmail Connection/i));

    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    fireEvent.click(screen.getByRole("button", { name: /Delete Playbook/i }));
    await waitFor(() =>
      expect(apiClient.deletePlaybook).toHaveBeenCalledWith("tok_saved", "custom_signal_pitch")
    );

    fireEvent.click(screen.getByRole("button", { name: "Onboarding & Setup" }));
    expect(screen.getByText(/Product One-Pager \/ Deck PDF/i)).toBeInTheDocument();
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).not.toBeNull();
    const pdfFile = new File(["%PDF-1.4"], "deck.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });
    await waitFor(() => expect(apiClient.uploadResume).toHaveBeenCalledWith("tok_saved", pdfFile));
  });

  it("renders Obsidian GTM landing page without Job Hunt switcher, switches timeline tabs, and handles auth error paths", async () => {
    vi.mocked(apiClient.requestMagicLink).mockRejectedValueOnce(
      new ApiError(400, "Invalid email domain")
    );

    render(<TrustDashboard />);

    expect(screen.getByText(/Skip the spray-and-pray blaster/i)).toBeInTheDocument();
    expect(screen.getByText(/Live Trigger Signals:/i)).toBeInTheDocument();
    expect(screen.getByText(/GTM Pipeline & Signal CRM/i)).toBeInTheDocument();
    expect(screen.getByText(/Humanized emails\. Not AI slop\./i)).toBeInTheDocument();
    expect(screen.getByText(/Frequently asked questions/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Job Hunt" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Job Seeker Pro/i)).not.toBeInTheDocument();
    expect(screen.queryByText("$19")).not.toBeInTheDocument();

    // 3 GTM pricing tiers ($0, $7, $39)
    expect(screen.getByText("$0")).toBeInTheDocument();
    expect(screen.getByText("$7")).toBeInTheDocument();
    expect(screen.getByText("$39")).toBeInTheDocument();
    expect(screen.getByText(/Best for GTM/i)).toBeInTheDocument();

    // Live Product Timeline tabs
    fireEvent.click(screen.getByRole("tab", { name: "Immediately" }));
    expect(screen.getByText("2 Proof Cards")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Week 1 onward" }));
    expect(screen.getByText(/38\.9% reply/i)).toBeInTheDocument();

    // Auth error handling on hero capture form
    fireEvent.change(screen.getByLabelText(/Work or Personal Email/i), {
      target: { value: "bad@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Continue with Magic Code/i }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Invalid email domain"));
  });

  it("preserves localStorage token on non-401 error and clears token on 401 expiry", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_existing");
    vi.mocked(apiClient.getOverview).mockRejectedValueOnce(new ApiError(503, "Backend rebooting"));

    render(<TrustDashboard />);

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Backend rebooting")
    );
    expect(window.localStorage.getItem("gtm_outreach_copilot_token")).toBe("tok_existing");

    fireEvent.click(screen.getByRole("button", { name: /Retry Workspace/i }));
    await waitFor(() => screen.getByText(/Gmail Connection/i));

    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    vi.mocked(apiClient.getLedger).mockRejectedValueOnce(new ApiError(401, "Unauthorized"));
    fireEvent.change(screen.getByLabelText(/Filter by status/i), { target: { value: "REPLIED" } });
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Session expired. Please sign in again.")
    );
    expect(window.localStorage.getItem("gtm_outreach_copilot_token")).toBeNull();
  });

  it("preserves daily_cap=0 on Onboarding save and allows clearing/updating Playbook max_words", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_zero");
    vi.mocked(apiClient.updateWorkspace).mockResolvedValue({
      workspace: { ...mockOverview.workspace, daily_cap: 0 },
    });
    vi.mocked(apiClient.updateProfile).mockResolvedValue({ profile: mockOverview.profile });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "custom_signal_pitch",
        name: "Custom Signal Pitch",
        description: "Short",
        max_words: 85,
        tone: "direct",
        structure: ["hook"],
        highlight_targets: ["metric"],
      },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText(/Gmail Connection/i));

    fireEvent.change(screen.getByLabelText(/Daily Send Limit/i), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: /Save Targeting & Sign-Off/i }));
    await waitFor(() =>
      expect(apiClient.updateWorkspace).toHaveBeenCalledWith("tok_zero", {
        daily_cap: 0,
        timezone: "America/New_York",
      })
    );

    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    fireEvent.click(screen.getByRole("button", { name: /New Playbook/i }));
    fireEvent.change(screen.getByLabelText(/Template ID/i), { target: { value: "Custom Pitch!" } });
    const maxWordsEl = screen.getByLabelText(/Max Words/i) as HTMLInputElement;
    fireEvent.change(maxWordsEl, { target: { value: "" } });
    expect(maxWordsEl.value).toBe("");
    fireEvent.change(maxWordsEl, { target: { value: "85" } });
    fireEvent.click(screen.getByRole("button", { name: /Save Playbook/i }));

    await waitFor(() =>
      expect(apiClient.savePlaybook).toHaveBeenCalledWith(
        "tok_zero",
        expect.objectContaining({ slug: "custom_pitch", max_words: 85 }),
        true
      )
    );
  });

  it("avoids internal tech stack jargon and handles billing return notice and FAQ accordion", async () => {
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      onboarding: {
        workspace_mode: "PRODUCT_MARKETING",
        is_complete: false,
        completed_fields: ["active_links"],
        missing_fields: ["target_roles_or_icp", "locations_or_exclusions", "resume_or_summary"],
        completion_ratio: 0.2,
        next_prompt: "Share a 1-2 line summary of your product's core value proposition.",
      },
    });

    const { unmount } = render(<TrustDashboard />);

    const html = document.body.textContent ?? "";
    expect(html).not.toMatch(
      /\b(LangGraph|MultiFernet|Fernet|Redis|Groq|Firecrawl|Jina|Exa|CASA Tier 2|RFC 2822|Trust Front-Door)\b/
    );
    expect(html).not.toContain("`.ogg`");
    expect(screen.getByLabelText(/Work or Personal Email/i)).toHaveAttribute(
      "placeholder",
      "you@company.com"
    );

    const faqButton = screen.getByRole("button", {
      name: /Does GTM Outreach Copilot ever send an email without my approval\?/i,
    });
    fireEvent.click(faqButton);
    expect(
      screen.getByText(/Every cold buyer email pauses and waits for your explicit 1-tap approval/i)
    ).toBeInTheDocument();
    unmount();

    window.history.replaceState({}, "", "/?billing=success");
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_return");
    render(<TrustDashboard />);
    await waitFor(() =>
      expect(
        screen.getByText(/Subscription updated! Your new plan limits are now active\./i)
      ).toBeInTheDocument()
    );
    expect(screen.getByText("Value proposition or deck")).toBeInTheDocument();
    expect(screen.getByText("Ideal customer personas")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("target_roles_or_icp");
  });

  it("allows typing commas in Playbook inputs and normalizes scheme-less product URLs", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_ux");
    vi.mocked(apiClient.ingestLink).mockResolvedValue({
      status: "ingested",
      normalized_url: "https://tracepilot.dev/docs",
    });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "product_beta_invite",
        name: "Product Beta Invite",
        description: "Buying-signal hook",
        max_words: 120,
        tone: "direct",
        structure: ["hook", "proof", "soft_cta"],
        highlight_targets: ["metric", "source_url"],
      },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByPlaceholderText("https://yourproduct.com/docs"));

    fireEvent.change(screen.getByPlaceholderText("https://yourproduct.com/docs"), {
      target: { value: "tracepilot.dev/docs" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Add Link/i }));
    await waitFor(() =>
      expect(apiClient.ingestLink).toHaveBeenCalledWith(
        "tok_ux",
        "https://tracepilot.dev/docs",
        "docs"
      )
    );

    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    const structureEl = screen.getByLabelText(/Structure Steps/i) as HTMLInputElement;
    fireEvent.change(structureEl, { target: { value: "hook, proof, " } });
    expect(structureEl.value).toBe("hook, proof, ");
    fireEvent.change(structureEl, { target: { value: "hook, proof, soft_cta" } });

    const highlightsEl = screen.getByLabelText(/Auto-Highlight Targets/i) as HTMLInputElement;
    fireEvent.change(highlightsEl, { target: { value: "metric, " } });
    expect(highlightsEl.value).toBe("metric, ");
    fireEvent.change(highlightsEl, { target: { value: "metric, source_url" } });

    fireEvent.click(screen.getByRole("button", { name: /Save Playbook/i }));
    await waitFor(() =>
      expect(apiClient.savePlaybook).toHaveBeenCalledWith(
        "tok_ux",
        expect.objectContaining({
          structure: ["hook", "proof", "soft_cta"],
          highlight_targets: ["metric", "source_url"],
        }),
        true
      )
    );
  });

  it("renders GTM CRM sent-days-ago, follow-up due now, click-through sent email viewer, and handles async race protection", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_crm");
    const fourDaysAgo = new Date(Date.now() - 4 * 86_400_000).toISOString();
    const pastDue = new Date(Date.now() - 3_600_000).toISOString();

    vi.mocked(apiClient.getLedger).mockResolvedValue({
      rows: [
        {
          lead_id: "l_due",
          thread_id: "t_due",
          startup_id: "s_due",
          company_name: "Beacon Cloud",
          domain: "beaconcloud.io",
          website_url: "https://beaconcloud.io",
          contact_name: "Devon Park",
          contact_role: "VP Product",
          contact_email: "devon@beaconcloud.io",
          email_source: "https://beaconcloud.io/about",
          signal_source: "$6M Seed",
          funding_summary: "$6M Seed",
          lead_status: "SENT",
          thread_status: "ACTIVE",
          email_type_slug: "product_beta_invite",
          subject: "90s sandbox for Beacon onboarding",
          followup_step: 0,
          next_followup_at: pastDue,
          sent_at: fourDaysAgo,
          latest_sent_at: fourDaysAgo,
          sent_emails_count: 1,
          updated_at: fourDaysAgo,
          match_score: 0.91,
          match_reason: "Post-Seed onboarding scale",
        },
      ],
      analytics: {
        total_leads: 1,
        draft_ready_count: 0,
        retrying_contact_count: 0,
        sent_count: 1,
        active_threads: 1,
        followups_due_count: 1,
        replied_count: 0,
        user_handling_count: 0,
        ooo_paused_count: 0,
        bounced_count: 0,
        completed_count: 0,
        reply_rate_pct: 0,
        playbook_breakdown: [],
      },
      warmup: mockOverview.warmup,
    });

    vi.mocked(apiClient.getLedgerThread).mockResolvedValue({
      thread_id: "t_due",
      lead_id: "l_due",
      startup_id: "s_due",
      company_name: "Beacon Cloud",
      domain: "beaconcloud.io",
      website_url: "https://beaconcloud.io",
      signal_source: "$6M Seed",
      signal_url: "https://beaconcloud.io/blog/seed",
      funding_summary: "$6M Seed",
      contact_name: "Devon Park",
      contact_role: "VP Product",
      contact_email: "devon@beaconcloud.io",
      email_source: "https://beaconcloud.io/about",
      status: "ACTIVE",
      email_type_slug: "product_beta_invite",
      subject: "90s sandbox for Beacon onboarding",
      followup_step: 0,
      next_followup_at: pastDue,
      ooo_return_date: null,
      match_score: 0.91,
      match_reason: "Post-Seed onboarding scale",
      proof_points_used: ["proof_vektor"],
      sent_emails: [
        {
          id: "se_1",
          sequence_step: 0,
          recipient_email: "devon@beaconcloud.io",
          email_type_slug: "product_beta_invite",
          subject: "90s sandbox for Beacon onboarding",
          plain_body: "Devon, saw the $6M Seed news and prepared a 90s sandbox.\n\nBest,\nAlice",
          proof_points_used: ["proof_vektor"],
          has_resume_attachment: false,
          sent_at: fourDaysAgo,
        },
      ],
    });
    vi.mocked(apiClient.completeLedgerThread).mockResolvedValue({
      status: "completed",
      thread_id: "t_due",
      thread_status: "COMPLETED",
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText(/Needs you: 1/i));

    fireEvent.click(screen.getByRole("button", { name: /Needs you: 1/i }));
    await waitFor(() =>
      expect(apiClient.getLedger).toHaveBeenCalledWith("tok_crm", "ACTIVE", "", true)
    );
    expect(screen.getByText(/GTM Pipeline & Outreach CRM/i)).toBeInTheDocument();
    expect(screen.getByText("Account & Signal")).toBeInTheDocument();
    expect(screen.getByText("Sent 4 days ago")).toBeInTheDocument();
    expect(screen.getByText("Follow-up due now")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /View email/i }));
    await waitFor(() =>
      expect(apiClient.getLedgerThread).toHaveBeenCalledWith("tok_crm", "t_due")
    );
    expect(
      screen.getByText(/Devon, saw the \$6M Seed news and prepared a 90s sandbox\./i)
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Mark Sequence Complete/i }));
    await waitFor(() =>
      expect(apiClient.completeLedgerThread).toHaveBeenCalledWith("tok_crm", "t_due")
    );
    expect(screen.getByRole("dialog")).toHaveTextContent("Sequence complete");
  });

  it("opens interactive GTM sample thread preview from #crm-showcase and closes cleanly", () => {
    render(<TrustDashboard />);

    const showcaseSection = document.getElementById("crm-showcase");
    expect(showcaseSection).not.toBeNull();
    expect(showcaseSection).toHaveTextContent("Source: northstar.dev/team");

    const inspectButtons = screen.getAllByRole("button", { name: /Click to inspect full thread/i });
    expect(inspectButtons).toHaveLength(3);
    inspectButtons[0].focus();
    fireEvent.click(inspectButtons[0]);

    let dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Northstar Dev");
    expect(dialog).toHaveTextContent("Product Beta Invite");
    expect(dialog).toHaveTextContent("Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(inspectButtons[0]);

    const pmRows = showcaseSection!.querySelectorAll("tbody tr");
    fireEvent.click(pmRows[1]);
    dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Beacon Cloud");
    expect(dialog).toHaveTextContent("Buyer Reply Detected • Follow-Ups Halted");

    fireEvent.click(screen.getByRole("button", { name: /Close sample thread preview/i }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("supports WhatsApp & RCS setup, Digest & Growth loops, and one-tap Buyer Reply Receipt", async () => {
    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_part12");
    window.history.replaceState({}, "", "/?ref=ALICE2026");
    vi.mocked(apiClient.getChannels).mockResolvedValue({
      preferred_channel: "slack",
      channels: [
        {
          channel: "slack",
          label: "Slack Copilot",
          region_note: "US & Europe B2B / Tech",
          cost_note: "$0 API cost",
          status: "connected",
          connected: true,
          is_preferred: true,
          detail: "T_1",
          recommended: true,
        },
        {
          channel: "whatsapp",
          label: "WhatsApp Business",
          region_note: "Global Task Alerts & Approvals",
          cost_note: "Template + interactive quick replies",
          status: "ready",
          connected: false,
          is_preferred: false,
          detail: null,
          recommended: true,
        },
        {
          channel: "rcs",
          label: "Branded Carrier RCS",
          region_note: "Verified Android & iOS 18+ Carrier Messaging",
          cost_note: "Rich approval cards & quick replies",
          status: "ready",
          connected: false,
          is_preferred: false,
          detail: null,
          recommended: false,
        },
      ],
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByRole("button", { name: "Daily Copilot Channel" }));

    fireEvent.click(screen.getByRole("button", { name: "Daily Copilot Channel" }));
    await waitFor(() => screen.getByRole("heading", { name: /WhatsApp Business/i }));
    const generateButtons = screen.getAllByRole("button", { name: /verification code/i });
    fireEvent.click(generateButtons[0]);
    await waitFor(() => expect(apiClient.issueWhatsAppVerifyCode).toHaveBeenCalled());
    expect(screen.getAllByText(/777888/).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(generateButtons[1]);
    await waitFor(() => expect(apiClient.issueRCSVerifyCode).toHaveBeenCalled());
    expect(screen.getAllByText(/444555/).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    await waitFor(() => screen.getByRole("button", { name: /Share Reply Receipt/i }));
    fireEvent.click(screen.getByRole("button", { name: /Share Reply Receipt/i }));
    await waitFor(() =>
      expect(
        screen.getAllByText(/12 emails sent -> 3 buyer replies in 4 days/).length
      ).toBeGreaterThanOrEqual(1)
    );

    fireEvent.click(screen.getByRole("button", { name: "Digest & Growth" }));
    await waitFor(() => screen.getByText("NovaInfra"));
    expect(screen.getByText(/J\*\*\* D\*\*/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /1-Click Unlock/i }));
    await waitFor(() =>
      expect(apiClient.unlockDigestStartup).toHaveBeenCalledWith("tok_part12", "s_dig_1", true)
    );
    expect(screen.getByText(/jane@novainfra\.ai/)).toBeInTheDocument();
    expect(screen.getAllByText(/ALICE2026/).length).toBeGreaterThanOrEqual(1);
  });

  it("renders support impersonation banner and avoids em/en dashes in UI prose", async () => {
    const { unmount } = render(<TrustDashboard />);
    const landingText = document.body.textContent ?? "";
    expect(landingText).not.toMatch(/[\u2013\u2014]/);
    unmount();

    window.localStorage.setItem("gtm_outreach_copilot_token", "tok_imp");
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      impersonation: {
        active: true,
        impersonated_by: "admin_1",
        mode: "READ_ONLY",
      },
    });

    render(<TrustDashboard />);
    await waitFor(() =>
      expect(screen.getByText(/Support Impersonation Active \(Read-Only\)/i)).toBeInTheDocument(),
    );
    expect(document.body.textContent ?? "").not.toMatch(/[\u2013\u2014]/);
  });
});
