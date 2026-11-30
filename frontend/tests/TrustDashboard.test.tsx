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
    apiBaseUrl: "http://localhost:8000",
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
    getReplyReceiptSvgUrl: vi.fn().mockReturnValue("http://localhost:8000/api/v1/growth/reply-receipt/card.svg"),
    getTailoredResumePreviewUrl: vi.fn().mockReturnValue("http://localhost:8000/api/v1/dashboard/resume/tailor-preview"),
  },
}));

const mockOverview = {
  user: { id: "u1", email: "alice@builder.dev", full_name: "Alice", plan_tier: "JOB_PRO" as const },
  workspace: {
    id: "w1",
    name: "Default",
    mode: "JOB_HUNT" as const,
    timezone: "America/New_York",
    daily_cap: 15,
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
    plan_tier: "JOB_PRO" as const,
    warmup_enabled: true,
    warmup_day: 2,
    warmup_cap: 3,
    plan_cap: 15,
    workspace_daily_cap: 15,
    effective_daily_limit: 3,
    sent_today: 1,
    queued_today: 0,
    remaining_today: 2,
    local_date: "2026-11-29",
  },
  profile: {
    full_name: "Alice",
    headline: null,
    workspace_mode: "JOB_HUNT" as const,
    target_roles: ["Founding Engineer"],
    years_of_experience: 2,
    seniority_level: "early_career" as const,
    preferred_locations: ["SF"],
    excluded_companies: [],
    excluded_industries: [],
    active_links: { github: "https://github.com/alice" },
    resume_summary: null,
    value_proposition: null,
    sign_off: "Best,\nAlice",
    daily_cap: 15,
    timezone: "America/New_York",
    active_email_type_slug: "founder_technical_pitch",
    followup_auto_send: false,
    writing_rules: {},
  },
  proof_count: 1,
  resume: null,
  onboarding: { is_complete: true, missing_fields: [], prompt_message: null },
  preferred_channel: "slack" as const,
  connected_channels: { slack: "T_1" },
};

describe("TrustDashboard", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
    vi.mocked(apiClient.getOverview).mockResolvedValue(mockOverview);
    vi.mocked(apiClient.listProofCards).mockResolvedValue({
      proof_cards: [
        {
          proof_id: "p1",
          source_url: "https://github.com/alice/kv",
          category: "project",
          headline: "Built Bitcask Go KV",
          concrete_details: "100k ops/sec",
          tags: ["go"],
          last_crawled_at: "2026-11-29T00:00:00Z",
        },
      ],
    });
    vi.mocked(apiClient.listPlaybooks).mockResolvedValue({
      active_slug: "founder_technical_pitch",
      playbooks: [
        {
          slug: "founder_technical_pitch",
          name: "Founder Technical Pitch",
          description: "Zero slop pitch",
          max_words: 120,
          tone: "direct",
          structure: ["hook", "proof"],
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
          company_name: "Acme AI",
          domain: "acme.ai",
          website_url: "https://acme.ai",
          contact_name: "Jane Founder",
          contact_email: "jane@acme.ai",
          email_source: "https://acme.ai/about",
          lead_status: "SENT",
          thread_status: "REPLIED",
          email_type_slug: "founder_technical_pitch",
          subject: "Go KV storage",
          followup_step: 1,
          next_followup_at: null,
          sent_at: "2026-11-29T09:00:00Z",
          updated_at: "2026-11-29T10:00:00Z",
          match_score: 0.94,
          match_reason: "Go systems overlap",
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
            slug: "founder_technical_pitch",
            name: "Founder Technical Pitch",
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
          target_roles: ["Backend Engineer"],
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
      referral_url: "https://app.example.com/?ref=ALICE2026",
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
        headline: "12 emails sent -> 3 founder replies in 4 days",
        emails_sent: 12,
        replies_received: 3,
        reply_rate_pct: 25.0,
        window_days: 4,
        workspace_mode: "JOB_HUNT",
        top_playbook_name: "Founder Technical Pitch",
        generated_at: "2026-11-30T10:00:00Z",
        share_text: "12 emails sent -> 3 founder replies in 4 days",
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
      brand_name: "FounderPilot",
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
        tier: "JOB_PRO",
        name: "Job Seeker Pro",
        price_display: "$19",
        billing_interval: "month",
        daily_send_limit: 15,
        max_workspaces: 2,
        gmail_send_enabled: true,
        followups_enabled: true,
        custom_playbooks_enabled: true,
        reply_prep_enabled: true,
        ab_analytics_enabled: false,
        slack_enabled: true,
        sendblue_enabled: true,
        features: ["15 sends/day"],
      },
      subscription: null,
      plans: [
        {
          tier: "JOB_PRO",
          name: "Job Seeker Pro",
          price_display: "$19",
          billing_interval: "month",
          daily_send_limit: 15,
          max_workspaces: 2,
          gmail_send_enabled: true,
          followups_enabled: true,
          custom_playbooks_enabled: true,
          reply_prep_enabled: true,
          ab_analytics_enabled: false,
          slack_enabled: true,
          sendblue_enabled: true,
          features: ["15 sends/day"],
        },
        {
          tier: "GROWTH",
          name: "Growth / Product Marketing",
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

  it("authenticates via magic-link code and switches mode, playbooks, ledger, Sendblue Verify, and billing", async () => {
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
      workspace: { id: "w1", name: "Default", mode: "JOB_HUNT" },
    });
    vi.mocked(apiClient.updateWorkspace).mockResolvedValue({
      workspace: { ...mockOverview.workspace, mode: "PRODUCT_MARKETING" },
    });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "founder_technical_pitch",
        name: "Founder Technical Pitch",
        description: "Zero slop pitch",
        max_words: 95,
        tone: "direct",
        structure: ["hook"],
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
      target: { value: "alice@builder.dev" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Continue with Magic Code/i }));

    await waitFor(() => screen.getByRole("button", { name: /Verify & Enter Workspace/i }));
    fireEvent.click(screen.getByRole("button", { name: /Verify & Enter Workspace/i }));

    await waitFor(() => screen.getByText(/Gmail Connection/i));
    expect(screen.getByText(/Built Bitcask Go KV/i)).toBeInTheDocument();
    expect(screen.getByText("Job Seeker Pro")).toBeInTheDocument();
    expect(screen.getByText("Send emails")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b(JOB_PRO|OAuth|SENDBLUE)\b/);
    expect(document.body.textContent).not.toContain("googleapis.com/auth");

    // Switch workspace mode
    fireEvent.click(screen.getByRole("button", { name: /Product Marketing/i }));
    await waitFor(() =>
      expect(apiClient.updateWorkspace).toHaveBeenCalledWith("tok_abc", {
        mode: "PRODUCT_MARKETING",
      })
    );

    // Playbooks tab
    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    fireEvent.click(screen.getByRole("button", { name: /Save Playbook/i }));
    await waitFor(() => expect(apiClient.savePlaybook).toHaveBeenCalled());

    // Ledger & Analytics tab
    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    expect(screen.getByText("Acme AI")).toBeInTheDocument();
    expect(screen.getAllByText("100%").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Playbook A/B Reply Analytics")).toBeInTheDocument();
    expect(screen.getAllByText("Founder Technical Pitch").length).toBeGreaterThanOrEqual(2);

    // Daily Copilot Channel -> iMessage verification code
    fireEvent.click(screen.getByRole("button", { name: "Daily Copilot Channel" }));
    fireEvent.click(screen.getByRole("button", { name: /Get iMessage verification code/i }));
    await waitFor(() => expect(screen.getByText("K9M4P2")).toBeInTheDocument());

    // Plan & Billing tab -> checkout
    fireEvent.click(screen.getByRole("button", { name: "Plan & Billing" }));
    fireEvent.click(screen.getByRole("button", { name: /Upgrade to Growth/i }));
    await waitFor(() =>
      expect(apiClient.createCheckout).toHaveBeenCalledWith("tok_abc", "GROWTH", "dodo")
    );
  });

  it("supports custom playbook deletion, PDF resume upload, and preserves session on non-401 refresh error", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_saved");
    vi.mocked(apiClient.listPlaybooks).mockResolvedValue({
      active_slug: "custom_audit",
      playbooks: [
        {
          slug: "founder_technical_pitch",
          name: "Founder Technical Pitch",
          description: "Zero slop pitch",
          max_words: 120,
          tone: "direct",
          structure: ["hook", "proof"],
          highlight_targets: ["metric"],
        },
        {
          slug: "custom_audit",
          name: "Custom Audit",
          description: "Short audit",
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
        filename: "cv.pdf",
        content_type: "application/pdf",
        size_bytes: 2048,
        sha256: "abc",
        uploaded_at: "2026-11-29T00:00:00Z",
      },
      extracted_chars: 512,
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText(/Gmail Connection/i));

    // Delete custom playbook
    fireEvent.click(screen.getByRole("button", { name: "Playbooks" }));
    fireEvent.click(screen.getByRole("button", { name: /Delete Playbook/i }));
    await waitFor(() =>
      expect(apiClient.deletePlaybook).toHaveBeenCalledWith("tok_saved", "custom_audit")
    );

    // Upload resume PDF
    fireEvent.click(screen.getByRole("button", { name: "Onboarding & Setup" }));
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).not.toBeNull();
    const pdfFile = new File(["%PDF-1.4"], "cv.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });
    await waitFor(() => expect(apiClient.uploadResume).toHaveBeenCalledWith("tok_saved", pdfFile));
  });

  it("renders hybrid editorial landing page sections, switches hero preview mode & timeline tabs, and handles auth error paths", async () => {
    vi.mocked(apiClient.requestMagicLink).mockRejectedValueOnce(
      new ApiError(400, "Invalid email domain")
    );

    render(<TrustDashboard />);

    // Hero editorial copy + ATS vs Direct + Zero-Slop + Pricing + FAQ
    expect(screen.getByText(/Skip the ATS queue/i)).toBeInTheDocument();
    expect(screen.getByText(/Humanized emails\. Not AI slop\./i)).toBeInTheDocument();
    expect(screen.getByText(/Auto-rejected \(42s\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Frequently asked questions/i)).toBeInTheDocument();

    // Preview workspace mode toggle on landing page (updates hero + Problem vs Direct Proof)
    fireEvent.click(screen.getByRole("button", { name: "Product Marketing" }));
    expect(screen.getByText(/Skip the spray-and-pray blaster/i)).toBeInTheDocument();
    expect(screen.getByText(/Spray-and-Pray Outbound Sequencers/i)).toBeInTheDocument();

    // Pricing parity with backend PLAN_ENTITLEMENTS ($0 forever, $7/week, $19/month, $39/month)
    expect(screen.getByText("$7")).toBeInTheDocument();
    expect(screen.getByText(/Run it yourself: Free & Weekly Sprint/i)).toBeInTheDocument();

    // Live Product Timeline tabs (Immediately -> About 5 minutes -> Week 1 onward)
    fireEvent.click(screen.getByRole("tab", { name: "Immediately" }));
    expect(screen.getByText("2 Proof Cards")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Week 1 onward" }));
    expect(screen.getByText(/38\.9% reply/i)).toBeInTheDocument();

    // Optional full name toggle on single-input pill hero bar
    fireEvent.click(screen.getByRole("button", { name: /\+ Add full name/i }));
    expect(screen.getByLabelText(/Full Name \(optional\)/i)).toBeInTheDocument();

    // Auth error handling on hero capture form
    fireEvent.change(screen.getByLabelText(/Work or Personal Email/i), {
      target: { value: "bad@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Continue with Magic Code/i }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Invalid email domain"));
  });

  it("preserves localStorage token and offers Retry Workspace on non-401 error, while clearing token on 401 expiry", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_existing");
    vi.mocked(apiClient.getOverview).mockRejectedValueOnce(new ApiError(503, "Backend rebooting"));

    render(<TrustDashboard />);

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Backend rebooting")
    );
    expect(window.localStorage.getItem("outreach_copilot_token")).toBe("tok_existing");

    // Clicking Retry Workspace recovers once backend is healthy
    fireEvent.click(screen.getByRole("button", { name: /Retry Workspace/i }));
    await waitFor(() => screen.getByText(/Gmail Connection/i));

    // 401 on ledger filter clears token and returns to landing page with expired message
    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    vi.mocked(apiClient.getLedger).mockRejectedValueOnce(new ApiError(401, "Unauthorized"));
    fireEvent.change(screen.getByLabelText(/Filter by status/i), { target: { value: "REPLIED" } });
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Session expired. Please sign in again.")
    );
    expect(window.localStorage.getItem("outreach_copilot_token")).toBeNull();
  });

  it("preserves daily_cap=0 on Onboarding save and allows clearing/updating Playbook max_words", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_zero");
    vi.mocked(apiClient.updateWorkspace).mockResolvedValue({
      workspace: { ...mockOverview.workspace, daily_cap: 0 },
    });
    vi.mocked(apiClient.updateProfile).mockResolvedValue({ profile: mockOverview.profile });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "custom_pitch",
        name: "Custom Pitch",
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

  it("avoids internal tech stack jargon and literal backticks on the landing page and handles billing return notice", async () => {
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

    unmount();
    window.history.replaceState({}, "", "/?billing=success");
    window.localStorage.setItem("outreach_copilot_token", "tok_return");
    render(<TrustDashboard />);
    await waitFor(() =>
      expect(
        screen.getByText(/Subscription updated! Your new plan limits are now active\./i)
      ).toBeInTheDocument()
    );
    expect(window.location.search).toBe("");
  });

  it("formats incomplete onboarding fields without raw enum slugs, opens FAQ accordion, and handles OAuth error redirects", async () => {
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      onboarding: {
        workspace_mode: "JOB_HUNT",
        is_complete: false,
        completed_fields: ["active_links"],
        missing_fields: ["target_roles_or_icp", "locations_or_exclusions", "sign_off"],
        completion_ratio: 0.2,
        next_prompt: "What target roles should I pitch you for?",
      },
    });

    // 1. Landing page Radix Accordion interaction
    const { unmount } = render(<TrustDashboard />);
    const faqButton = screen.getByRole("button", {
      name: /Does Outreach Copilot ever send an email without my approval\?/i,
    });
    fireEvent.click(faqButton);
    expect(
      screen.getByText(/Every cold email pauses and waits for your explicit 1-tap approval/i)
    ).toBeInTheDocument();
    unmount();

    // 2. Dashboard incomplete onboarding + ?gmail=error notice
    window.history.replaceState({}, "", "/?gmail=error");
    window.localStorage.setItem("outreach_copilot_token", "tok_incomplete");
    render(<TrustDashboard />);

    await waitFor(() =>
      expect(
        screen.getByText(/Gmail authorization expired or could not be completed/i)
      ).toBeInTheDocument()
    );
    expect(screen.getByText(/What target roles should I pitch you for\?/i)).toBeInTheDocument();
    expect(screen.getByText("Target roles or personas")).toBeInTheDocument();
    expect(screen.getByText("Locations or exclusions")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("target_roles_or_icp");
    expect(document.body.textContent).not.toContain("locations_or_exclusions");
  });

  it("allows typing commas in Playbook structure/highlights, normalizes scheme-less proof URLs, and formats marketing onboarding fields", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_ux");
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      workspace: { ...mockOverview.workspace, mode: "PRODUCT_MARKETING" },
      profile: { ...mockOverview.profile, workspace_mode: "PRODUCT_MARKETING" },
      onboarding: {
        workspace_mode: "PRODUCT_MARKETING",
        is_complete: false,
        completed_fields: [],
        missing_fields: ["resume_or_summary"],
        completion_ratio: 0.8,
        next_prompt: "Share a 1-2 line summary of your product's core value proposition.",
      },
    });
    vi.mocked(apiClient.ingestLink).mockResolvedValue({
      status: "ingested",
      normalized_url: "https://github.com/alice/fast-store",
    });
    vi.mocked(apiClient.savePlaybook).mockResolvedValue({
      status: "saved",
      playbook: {
        slug: "founder_technical_pitch",
        name: "Founder Technical Pitch",
        description: "Zero slop pitch",
        max_words: 120,
        tone: "direct",
        structure: ["hook", "proof", "soft_cta"],
        highlight_targets: ["metric", "source_url"],
      },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText("Value proposition or deck"));

    // Scheme-less proof URL auto-normalizes with https://
    fireEvent.change(screen.getByPlaceholderText("https://github.com/you/project"), {
      target: { value: "github.com/alice/fast-store" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Add Link/i }));
    await waitFor(() =>
      expect(apiClient.ingestLink).toHaveBeenCalledWith(
        "tok_ux",
        "https://github.com/alice/fast-store",
        "github"
      )
    );

    // Playbook comma-separated inputs preserve trailing commas/spaces while typing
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

  it("renders CRM sent-days-ago, follow-up due now, click-through sent email viewer, and completes sequence", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_crm");
    const fourDaysAgo = new Date(Date.now() - 4 * 86_400_000).toISOString();
    const pastDue = new Date(Date.now() - 3_600_000).toISOString();

    vi.mocked(apiClient.getLedger).mockResolvedValue({
      rows: [
        {
          lead_id: "l_due",
          thread_id: "t_due",
          startup_id: "s_due",
          company_name: "Vektor Labs",
          domain: "vektor.dev",
          website_url: "https://vektor.dev",
          contact_name: "Sam Chen",
          contact_role: "CTO",
          contact_email: "sam@vektor.dev",
          email_source: "https://vektor.dev/team",
          signal_source: "YC W25",
          funding_summary: "$4.2M Seed",
          lead_status: "SENT",
          thread_status: "ACTIVE",
          email_type_slug: "founder_technical_pitch",
          subject: "WAL recovery latency",
          followup_step: 0,
          next_followup_at: pastDue,
          sent_at: fourDaysAgo,
          latest_sent_at: fourDaysAgo,
          sent_emails_count: 1,
          updated_at: fourDaysAgo,
          match_score: 0.95,
          match_reason: "Storage systems match",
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
      company_name: "Vektor Labs",
      domain: "vektor.dev",
      website_url: "https://vektor.dev",
      signal_source: "YC W25",
      signal_url: "https://yc.com/companies/vektor",
      funding_summary: "$4.2M Seed",
      contact_name: "Sam Chen",
      contact_role: "CTO",
      contact_email: "sam@vektor.dev",
      email_source: "https://vektor.dev/team",
      status: "ACTIVE",
      email_type_slug: "founder_technical_pitch",
      subject: "WAL recovery latency",
      followup_step: 0,
      next_followup_at: pastDue,
      ooo_return_date: null,
      match_score: 0.95,
      match_reason: "Storage systems match",
      proof_points_used: ["proof_kv"],
      sent_emails: [
        {
          id: "se_1",
          sequence_step: 0,
          recipient_email: "sam@vektor.dev",
          email_type_slug: "founder_technical_pitch",
          subject: "WAL recovery latency",
          plain_body: "Sam, saw your WAL note and built a 100k ops/s engine.\n\nBest,\nAlice",
          proof_points_used: ["proof_kv"],
          has_resume_attachment: true,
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

    // Jump via telemetry Needs you button directly to CRM ledger (triggers dueNow filter)
    fireEvent.click(screen.getByRole("button", { name: /Needs you: 1/i }));
    await waitFor(() =>
      expect(apiClient.getLedger).toHaveBeenCalledWith("tok_crm", "ACTIVE", "", true)
    );
    expect(screen.getByText(/Candidate Outreach CRM & Ledger/i)).toBeInTheDocument();
    expect(screen.getByText("Sent 4 days ago")).toBeInTheDocument();
    expect(screen.getByText("Follow-up due now")).toBeInTheDocument();
    expect(screen.getByText("YC W25")).toBeInTheDocument();

    // Click View email to inspect full dispatched plain_body
    fireEvent.click(screen.getByRole("button", { name: /View email/i }));
    await waitFor(() =>
      expect(apiClient.getLedgerThread).toHaveBeenCalledWith("tok_crm", "t_due")
    );
    expect(
      screen.getByText(/Sam, saw your WAL note and built a 100k ops\/s engine\./i)
    ).toBeInTheDocument();
    expect(screen.getByText("Resume PDF attached")).toBeInTheDocument();

    // Mark sequence complete from modal -> modal badge immediately updates to Sequence complete
    fireEvent.click(screen.getByRole("button", { name: /Mark Sequence Complete/i }));
    await waitFor(() =>
      expect(apiClient.completeLedgerThread).toHaveBeenCalledWith("tok_crm", "t_due")
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Sequence complete");
    expect(dialog).not.toHaveTextContent("Follow-up due now");

    // Close modal via Escape key
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("handles CRM thread fetch error with Retry and prevents out-of-order async race overwrite", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_race");
    const yesterdayLate = new Date();
    yesterdayLate.setDate(yesterdayLate.getDate() - 1);
    yesterdayLate.setHours(23, 30, 0, 0);

    vi.mocked(apiClient.getLedger).mockResolvedValue({
      rows: [
        {
          lead_id: "l_a",
          thread_id: "t_a",
          startup_id: "s_a",
          company_name: "Alpha Co",
          domain: "alpha.dev",
          website_url: "https://alpha.dev",
          contact_name: "Ada Alpha",
          contact_email: "ada@alpha.dev",
          email_source: null,
          lead_status: "SENT",
          thread_status: "ACTIVE",
          subject: "Alpha pitch",
          followup_step: 0,
          next_followup_at: null,
          sent_at: yesterdayLate.toISOString(),
          latest_sent_at: yesterdayLate.toISOString(),
          sent_emails_count: 1,
          updated_at: yesterdayLate.toISOString(),
          match_score: 0.9,
          match_reason: "Match A",
        },
        {
          lead_id: "l_b",
          thread_id: "t_b",
          startup_id: "s_b",
          company_name: "Beta Co",
          domain: "beta.dev",
          website_url: "https://beta.dev",
          contact_name: "Bob Beta",
          contact_email: "bob@beta.dev",
          email_source: null,
          lead_status: "SENT",
          thread_status: "ACTIVE",
          subject: "Beta pitch",
          followup_step: 0,
          next_followup_at: null,
          sent_at: yesterdayLate.toISOString(),
          latest_sent_at: yesterdayLate.toISOString(),
          sent_emails_count: 1,
          updated_at: yesterdayLate.toISOString(),
          match_score: 0.88,
          match_reason: "Match B",
        },
      ],
      analytics: {
        total_leads: 2,
        draft_ready_count: 0,
        retrying_contact_count: 0,
        sent_count: 2,
        active_threads: 2,
        followups_due_count: 0,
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

    let resolveSlowAlpha!: (val: Awaited<ReturnType<typeof apiClient.getLedgerThread>>) => void;
    const slowAlphaPromise = new Promise<Awaited<ReturnType<typeof apiClient.getLedgerThread>>>(
      (res) => {
        resolveSlowAlpha = res;
      }
    );

    const baseThreadDetail = {
      signal_source: null,
      signal_url: null,
      funding_summary: null,
      contact_name: null,
      contact_role: null,
      email_source: null,
      email_type_slug: null,
      next_followup_at: null,
      ooo_return_date: null,
    };

    vi.mocked(apiClient.getLedgerThread)
      .mockRejectedValueOnce(new ApiError(503, "Temporary network hiccup"))
      .mockResolvedValueOnce({
        ...baseThreadDetail,
        thread_id: "t_a",
        lead_id: "l_a",
        startup_id: "s_a",
        company_name: "Alpha Co",
        domain: "alpha.dev",
        website_url: "https://alpha.dev",
        contact_email: "ada@alpha.dev",
        status: "ACTIVE",
        subject: "Alpha pitch",
        followup_step: 0,
        match_score: 0.9,
        match_reason: "Match A",
        proof_points_used: [],
        sent_emails: [
          {
            id: "se_a",
            sequence_step: 0,
            recipient_email: "ada@alpha.dev",
            email_type_slug: null,
            subject: "Alpha pitch",
            plain_body: "Alpha email body",
            proof_points_used: [],
            has_resume_attachment: false,
            sent_at: yesterdayLate.toISOString(),
          },
        ],
      })
      .mockImplementationOnce(() => slowAlphaPromise)
      .mockResolvedValueOnce({
        ...baseThreadDetail,
        thread_id: "t_b",
        lead_id: "l_b",
        startup_id: "s_b",
        company_name: "Beta Co",
        domain: "beta.dev",
        website_url: "https://beta.dev",
        contact_email: "bob@beta.dev",
        status: "ACTIVE",
        subject: "Beta pitch",
        followup_step: 0,
        match_score: 0.88,
        match_reason: "Match B",
        proof_points_used: [],
        sent_emails: [
          {
            id: "se_b",
            sequence_step: 0,
            recipient_email: "bob@beta.dev",
            email_type_slug: null,
            subject: "Beta pitch",
            plain_body: "Beta email body",
            proof_points_used: [],
            has_resume_attachment: false,
            sent_at: yesterdayLate.toISOString(),
          },
        ],
      });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByRole("button", { name: "Ledger & Analytics" }));
    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));

    // Calendar day diff renders "Sent 1 day ago" for yesterday 23:30 even if < 24h elapsed
    expect(screen.getAllByText("Sent 1 day ago").length).toBeGreaterThanOrEqual(1);

    // 1. First open fails -> Retry succeeds
    const viewButtons = screen.getAllByRole("button", { name: /View email/i });
    fireEvent.click(viewButtons[0]);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Temporary network hiccup"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByText("Alpha email body")).toBeInTheDocument());
    fireEvent.keyDown(window, { key: "Escape" });

    // 2. Slow Alpha request followed immediately by fast Beta request -> Beta stays visible
    fireEvent.click(screen.getAllByRole("button", { name: /View email/i })[0]);
    fireEvent.keyDown(window, { key: "Escape" });
    fireEvent.click(screen.getAllByRole("button", { name: /View email/i })[1]);
    await waitFor(() => expect(screen.getByText("Beta email body")).toBeInTheDocument());

    resolveSlowAlpha({
      ...baseThreadDetail,
      thread_id: "t_a",
      lead_id: "l_a",
      startup_id: "s_a",
      company_name: "Alpha Co",
      domain: "alpha.dev",
      website_url: "https://alpha.dev",
      contact_email: "ada@alpha.dev",
      status: "ACTIVE",
      subject: "Alpha pitch",
      followup_step: 0,
      match_score: 0.9,
      match_reason: "Match A",
      proof_points_used: [],
      sent_emails: [
        {
          id: "se_a_stale",
          sequence_step: 0,
          recipient_email: "ada@alpha.dev",
          email_type_slug: null,
          subject: "Alpha pitch",
          plain_body: "Stale alpha body that must not overwrite",
          proof_points_used: [],
          has_resume_attachment: false,
          sent_at: yesterdayLate.toISOString(),
        },
      ],
    });
    await waitFor(() => expect(screen.getByText("Beta email body")).toBeInTheDocument());
    expect(screen.queryByText("Stale alpha body that must not overwrite")).not.toBeInTheDocument();
  });

  it("renders PumpGTM obsidian experience in Product Marketing mode across landing, setup, CRM, and offerings", async () => {
    const { unmount } = render(<TrustDashboard />);

    // Landing page Job Hunt CRM & service levels
    expect(screen.getByText(/Candidate Application CRM/i)).toBeInTheDocument();
    expect(screen.getByText(/Included Service Level Breakdown/i)).toBeInTheDocument();

    // Switch landing page preview to Product Marketing (PumpGTM experience)
    fireEvent.click(screen.getByRole("button", { name: "Product Marketing" }));
    expect(screen.getByText(/Live Trigger Signals:/i)).toBeInTheDocument();
    expect(screen.getByText(/GTM Pipeline & Signal CRM/i)).toBeInTheDocument();
    expect(screen.getByText(/Best for GTM/i)).toBeInTheDocument();
    unmount();

    // Authenticated Product Marketing workspace
    window.localStorage.setItem("outreach_copilot_token", "tok_gtm");
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      workspace: { ...mockOverview.workspace, mode: "PRODUCT_MARKETING" },
      profile: { ...mockOverview.profile, workspace_mode: "PRODUCT_MARKETING" },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByText(/Buying-Signal Radar/i));
    expect(screen.getByText(/Product Marketing • GTM/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    expect(screen.getByText(/GTM Pipeline & Outreach CRM/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Plan & Billing" }));
    expect(screen.getByText(/Service Capabilities by Offering Level/i)).toBeInTheDocument();
    expect(screen.getByText(/Best for GTM/i)).toBeInTheDocument();
  });

  it("opens interactive sample thread preview from #crm-showcase in both Job Hunt and Product Marketing modes with mobile-safe layout", () => {
    render(<TrustDashboard />);

    const showcaseSection = document.getElementById("crm-showcase");
    expect(showcaseSection).not.toBeNull();
    const showcaseTable = showcaseSection!.querySelector("table");
    expect(showcaseTable?.className).toContain("block md:table");
    expect(showcaseTable?.className).toContain("md:min-w-[760px]");

    // Desktop cell dividers are applied explicitly on non-last rows so md:border-0 on <tr> does not wipe them
    const rows = showcaseSection!.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(3);
    expect(rows[0].querySelector("td")?.className).toContain("md:border-b");
    expect(rows[2].querySelector("td")?.className).not.toContain("md:border-b");

    // Verified source URLs appear in the Founder & Source column
    expect(showcaseSection).toHaveTextContent("Source: yc.com/companies/acme-ai");

    // Job Hunt: click first sample row's "Click to inspect full thread" button (Acme AI)
    const inspectButtons = screen.getAllByRole("button", { name: /Click to inspect full thread/i });
    expect(inspectButtons).toHaveLength(3);
    inspectButtons[0].focus();
    fireEvent.click(inspectButtons[0]);

    let dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Acme AI");
    expect(dialog).toHaveTextContent("Initial Outreach (Day 0)");
    expect(dialog).toHaveTextContent("Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)");
    expect(dialog).toHaveTextContent(/crash-recovery consensus trace/i);

    // Long stepLabel badge allows wrapping on 375px mobile (overrides whitespace-nowrap)
    const fupBadge = screen.getByText("Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)");
    expect(fupBadge.className).toContain("whitespace-normal");
    expect(fupBadge.className).not.toContain("whitespace-nowrap");

    // Close button receives focus when drawer opens
    const closeBtn = screen.getByRole("button", { name: /Close sample thread preview/i });
    expect(document.activeElement).toBe(closeBtn);

    // Copy email works safely even if navigator.clipboard.writeText is absent
    const originalClipboard = navigator.clipboard;
    Object.defineProperty(navigator, "clipboard", { value: {}, configurable: true });
    try {
      const copyButtons = screen.getAllByRole("button", { name: /Copy email/i });
      fireEvent.click(copyButtons[0]);
      expect(screen.getByText("Copied")).toBeInTheDocument();
    } finally {
      Object.defineProperty(navigator, "clipboard", { value: originalClipboard, configurable: true });
    }

    // Escape closes the modal and restores focus to the triggering inspect button
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.activeElement).toBe(inspectButtons[0]);

    // Reopen and verify switching workspace mode closes any open sample modal cleanly
    fireEvent.click(inspectButtons[0]);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Product Marketing" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(showcaseSection).toHaveTextContent("Source: northstar.dev/team");

    // Product Marketing: click Northstar Dev sample row directly
    const northstarButton = screen
      .getAllByRole("button", { name: /Click to inspect full thread/i })[0];
    fireEvent.click(northstarButton);
    dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Northstar Dev");
    expect(dialog).toHaveTextContent("Product Beta Invite");
    expect(dialog).toHaveTextContent("Follow-Up #1 (Day +3 • Ready for 1-Tap Approval)");

    // Escape closes the modal
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    // Click second row (Beacon Cloud) via <tr> click to verify row click + buyer reply thread view
    const pmRows = showcaseSection!.querySelectorAll("tbody tr");
    fireEvent.click(pmRows[1]);
    dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Beacon Cloud");
    expect(dialog).toHaveTextContent("Buyer Reply Detected • Follow-Ups Halted");

    // Close via X button
    fireEvent.click(screen.getByRole("button", { name: /Close sample thread preview/i }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("supports experience guardrails, Phase 3 WhatsApp & RCS setup, Digest & Growth loops, and one-tap Reply Receipt", async () => {
    window.localStorage.setItem("outreach_copilot_token", "tok_part12");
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
    vi.mocked(apiClient.updateProfile).mockResolvedValue({
      profile: {
        ...mockOverview.profile,
        years_of_experience: 1,
        seniority_level: "new_grad",
      },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByLabelText(/Years of Experience/i));

    // 1. Experience & Seniority guardrails in OnboardingView
    const yearsInput = screen.getByLabelText(/Years of Experience/i) as HTMLInputElement;
    const senioritySelect = screen.getByLabelText(/Seniority Level/i) as HTMLSelectElement;
    fireEvent.change(yearsInput, { target: { value: "1" } });
    fireEvent.change(senioritySelect, { target: { value: "new_grad" } });
    fireEvent.click(screen.getByRole("button", { name: /Save Targeting & Sign-Off/i }));
    await waitFor(() =>
      expect(apiClient.updateProfile).toHaveBeenCalledWith(
        "tok_part12",
        expect.objectContaining({
          years_of_experience: 1,
          seniority_level: "new_grad",
        }),
      ),
    );

    // 2. Phase 3 Channels: WhatsApp Business & Branded Carrier RCS verification codes
    fireEvent.click(screen.getByRole("button", { name: "Daily Copilot Channel" }));
    await waitFor(() => screen.getByRole("heading", { name: /WhatsApp Business/i }));
    expect(screen.getByRole("heading", { name: /Branded Carrier RCS/i })).toBeInTheDocument();

    const generateButtons = screen.getAllByRole("button", { name: /verification code/i });
    fireEvent.click(generateButtons[0]);
    await waitFor(() => expect(apiClient.issueWhatsAppVerifyCode).toHaveBeenCalled());
    expect(screen.getAllByText(/777888/).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(generateButtons[1]);
    await waitFor(() => expect(apiClient.issueRCSVerifyCode).toHaveBeenCalled());
    expect(screen.getAllByText(/444555/).length).toBeGreaterThanOrEqual(1);

    // 3. One-tap Share Reply Receipt inside Ledger & Analytics
    fireEvent.click(screen.getByRole("button", { name: "Ledger & Analytics" }));
    await waitFor(() => screen.getByRole("button", { name: /Share Reply Receipt/i }));
    fireEvent.click(screen.getByRole("button", { name: /Share Reply Receipt/i }));
    await waitFor(() =>
      expect(
        screen.getAllByText(/12 emails sent -> 3 founder replies in 4 days/).length,
      ).toBeGreaterThanOrEqual(1),
    );

    // 4. Digest & Growth tab: founder unlock & referral deep link
    fireEvent.click(screen.getByRole("button", { name: "Digest & Growth" }));
    await waitFor(() => screen.getByText("NovaInfra"));
    expect(screen.getByText(/J\*\*\* D\*\*/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /1-Click Unlock/i }));
    await waitFor(() =>
      expect(apiClient.unlockDigestStartup).toHaveBeenCalledWith("tok_part12", "s_dig_1", true),
    );
    expect(screen.getByText(/jane@novainfra\.ai/)).toBeInTheDocument();
    expect(screen.getAllByText(/ALICE2026/).length).toBeGreaterThanOrEqual(1);
  });

  it("renders public daily digest and referral offer on landing page and allows clearing experience fields", async () => {
    window.history.replaceState({}, "", "/?ref=ALICE2026");
    vi.mocked(apiClient.getPublicReferralOffer).mockResolvedValue({
      code: "ALICE2026",
      valid: true,
      referee_bonus_days: 14,
      referrer_bonus_days: 14,
      headline: "Invite active: get 14 free days when you create your workspace.",
    });

    const { unmount } = render(<TrustDashboard />);
    await waitFor(() => screen.getByText("Hiring & Funded Startups Today"));
    expect(screen.getByText("NovaInfra")).toBeInTheDocument();
    expect(
      screen.getByText(/Invite active: get 14 free days when you create your workspace\./i),
    ).toBeInTheDocument();
    unmount();

    // Clearing years_of_experience and seniority_level sends explicit nulls
    window.localStorage.setItem("outreach_copilot_token", "tok_clear_exp");
    vi.mocked(apiClient.getOverview).mockResolvedValueOnce({
      ...mockOverview,
      profile: {
        ...mockOverview.profile,
        years_of_experience: 2,
        seniority_level: "early_career",
      },
    });
    vi.mocked(apiClient.updateProfile).mockResolvedValue({
      profile: {
        ...mockOverview.profile,
        years_of_experience: null,
        seniority_level: null,
      },
    });

    render(<TrustDashboard />);
    await waitFor(() => screen.getByLabelText(/Years of Experience/i));
    fireEvent.change(screen.getByLabelText(/Years of Experience/i), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText(/Seniority Level/i), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /Save Targeting & Sign-Off/i }));
    await waitFor(() =>
      expect(apiClient.updateProfile).toHaveBeenCalledWith(
        "tok_clear_exp",
        expect.objectContaining({
          years_of_experience: null,
          seniority_level: null,
        }),
      ),
    );
  });
});
