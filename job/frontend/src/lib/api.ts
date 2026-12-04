import type {
  BillingSummaryResponse,
  ChannelOptionStatus,
  ChannelType,
  DashboardOverview,
  EmailTypeConfig,
  LedgerResponse,
  PlanTier,
  ProofCard,
  PublicDigestResponse,
  PublicReferralOffer,
  RCSVerifyChallenge,
  ReferralInfoResponse,
  ReferralRedeemResult,
  ReplyReceiptResponse,
  SendblueVerifyChallenge,
  TelegramVerifyChallenge,
  ThreadDetailResponse,
  UnlockedStartupContact,
  UserProfile,
  VerifyAuthResponse,
  WhatsAppVerifyChallenge,
  WorkspaceMode,
} from "./types";

const API_BASE = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"
).replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function requestJson<T>(
  path: string,
  options: RequestInit & { token?: string | null } = {}
): Promise<T> {
  const { token, headers, ...rest } = options;
  const mergedHeaders = new Headers(headers);
  if (token) {
    mergedHeaders.set("Authorization", `Bearer ${token}`);
  }
  if (!(rest.body instanceof FormData) && !mergedHeaders.has("Content-Type")) {
    mergedHeaders.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...rest,
    headers: mergedHeaders,
    credentials: "include",
  });

  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const errBody = (await res.json()) as { detail?: string };
      if (errBody.detail) detail = errBody.detail;
    } catch {
      // ignore non-JSON error bodies
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const apiClient = {
  apiBaseUrl: API_BASE,

  requestMagicLink(email: string, fullName?: string) {
    return requestJson<{ status: string; expires_in_seconds: number; dev_code?: string }>(
      "/api/v1/auth/magic-link",
      {
        method: "POST",
        body: JSON.stringify({ email, full_name: fullName || null }),
      }
    );
  },

  verifyMagicCode(email: string, code: string, referralCode?: string | null) {
    return requestJson<VerifyAuthResponse>("/api/v1/auth/verify", {
      method: "POST",
      body: JSON.stringify({
        email,
        code,
        referral_code: referralCode || null,
      }),
    });
  },

  logout(token: string | null) {
    return requestJson<{ status: string }>("/api/v1/auth/logout", {
      method: "POST",
      token,
    });
  },

  getOverview(token: string | null) {
    return requestJson<DashboardOverview>("/api/v1/dashboard/overview", { token });
  },

  updateWorkspace(
    token: string | null,
    payload: {
      mode?: WorkspaceMode;
      daily_cap?: number;
      timezone?: string;
      warmup_enabled?: boolean;
      name?: string;
    }
  ) {
    return requestJson<{ workspace: DashboardOverview["workspace"] }>(
      "/api/v1/dashboard/workspace",
      {
        method: "PATCH",
        token,
        body: JSON.stringify(payload),
      }
    );
  },

  updateProfile(token: string | null, payload: Partial<UserProfile>) {
    return requestJson<{ profile: UserProfile }>("/api/v1/dashboard/profile", {
      method: "PATCH",
      token,
      body: JSON.stringify(payload),
    });
  },

  ingestLink(token: string | null, url: string, label?: string) {
    return requestJson<{ status: string; normalized_url: string }>(
      "/api/v1/dashboard/onboarding/links",
      {
        method: "POST",
        token,
        body: JSON.stringify({ url, label: label || null }),
      }
    );
  },

  listProofCards(token: string | null) {
    return requestJson<{ proof_cards: ProofCard[] }>("/api/v1/dashboard/proof-cards", {
      token,
    });
  },

  deleteProofCard(token: string | null, proofId: string) {
    return requestJson<{ status: string }>(
      `/api/v1/dashboard/proof-cards/${encodeURIComponent(proofId)}`,
      {
        method: "DELETE",
        token,
      }
    );
  },

  uploadResume(token: string | null, file: File) {
    const form = new FormData();
    form.append("file", file);
    return requestJson<{
      status: string;
      resume: DashboardOverview["resume"];
      extracted_chars: number;
      inferred_years_of_experience?: number | null;
      inferred_seniority_level?: string | null;
    }>("/api/v1/dashboard/onboarding/resume", {
      method: "POST",
      token,
      body: form,
    });
  },

  getGmailAuthorizeUrl(token: string | null, includeCalendar: boolean) {
    const params = new URLSearchParams({
      include_calendar: String(includeCalendar),
    });
    return requestJson<{ authorize_url: string; state: string; scopes: string[] }>(
      `/api/v1/dashboard/gmail/authorize?${params.toString()}`,
      { token }
    );
  },

  revokeGmail(token: string | null) {
    return requestJson<{ status: string; revoked_locally: boolean }>(
      "/api/v1/dashboard/gmail/revoke",
      { method: "POST", token }
    );
  },

  listPlaybooks(token: string | null) {
    return requestJson<{ active_slug: string; playbooks: EmailTypeConfig[] }>(
      "/api/v1/dashboard/playbooks",
      { token }
    );
  },

  savePlaybook(token: string | null, playbook: EmailTypeConfig, setActive: boolean) {
    return requestJson<{ status: string; playbook: EmailTypeConfig }>(
      `/api/v1/dashboard/playbooks/${encodeURIComponent(playbook.slug)}?set_active=${String(setActive)}`,
      {
        method: "PUT",
        token,
        body: JSON.stringify(playbook),
      }
    );
  },

  deletePlaybook(token: string | null, slug: string) {
    return requestJson<{ status: string }>(
      `/api/v1/dashboard/playbooks/${encodeURIComponent(slug)}`,
      {
        method: "DELETE",
        token,
      }
    );
  },

  getLedger(token: string | null, statusFilter?: string, search?: string, dueNow?: boolean) {
    const params = new URLSearchParams();
    if (statusFilter) params.set("status_filter", statusFilter);
    if (search) params.set("search", search);
    if (dueNow) params.set("due_now", "true");
    const qs = params.toString();
    return requestJson<LedgerResponse>(`/api/v1/dashboard/ledger${qs ? `?${qs}` : ""}`, {
      token,
    });
  },

  getLedgerThread(token: string | null, threadId: string) {
    return requestJson<ThreadDetailResponse>(
      `/api/v1/dashboard/ledger/threads/${encodeURIComponent(threadId)}`,
      { token }
    );
  },

  completeLedgerThread(token: string | null, threadId: string) {
    return requestJson<{ status: string; thread_id: string; thread_status: string }>(
      `/api/v1/dashboard/ledger/threads/${encodeURIComponent(threadId)}/complete`,
      {
        method: "POST",
        token,
      }
    );
  },

  getChannels(token: string | null) {
    return requestJson<{ preferred_channel: ChannelType; channels: ChannelOptionStatus[] }>(
      "/api/v1/dashboard/channels",
      { token }
    );
  },

  selectChannel(token: string | null, channel: ChannelType) {
    return requestJson<{ status: string; preferred_channel: ChannelType }>(
      "/api/v1/dashboard/channels/select",
      {
        method: "POST",
        token,
        body: JSON.stringify({ channel }),
      }
    );
  },

  issueSendblueVerifyCode(token: string | null) {
    return requestJson<SendblueVerifyChallenge>(
      "/api/v1/dashboard/channels/sendblue/verify-code",
      {
        method: "POST",
        token,
      }
    );
  },

  issueTelegramVerifyCode(token: string | null) {
    return requestJson<TelegramVerifyChallenge>(
      "/api/v1/dashboard/channels/telegram/verify-code",
      {
        method: "POST",
        token,
      }
    );
  },

  issueWhatsAppVerifyCode(token: string | null) {
    return requestJson<WhatsAppVerifyChallenge>(
      "/api/v1/dashboard/channels/whatsapp/verify-code",
      {
        method: "POST",
        token,
      }
    );
  },

  issueRCSVerifyCode(token: string | null) {
    return requestJson<RCSVerifyChallenge>("/api/v1/dashboard/channels/rcs/verify-code", {
      method: "POST",
      token,
    });
  },

  getPublicDigest(limit = 8) {
    return requestJson<PublicDigestResponse>(`/api/v1/growth/digest?limit=${limit}`);
  },

  unlockDigestStartup(token: string | null, startupId: string, createLead = true) {
    return requestJson<UnlockedStartupContact>(
      `/api/v1/growth/digest/${encodeURIComponent(startupId)}/unlock?create_lead=${String(createLead)}`,
      {
        method: "POST",
        token,
      }
    );
  },

  getReferrals(token: string | null) {
    return requestJson<ReferralInfoResponse>("/api/v1/growth/referrals", { token });
  },

  getPublicReferralOffer(code: string) {
    return requestJson<PublicReferralOffer>(
      `/api/v1/growth/referrals/offer/${encodeURIComponent(code)}`
    );
  },

  redeemReferral(token: string | null, referralCode: string) {
    return requestJson<ReferralRedeemResult>("/api/v1/growth/referrals/redeem", {
      method: "POST",
      token,
      body: JSON.stringify({ referral_code: referralCode }),
    });
  },

  getReplyReceipt(token: string | null, windowDays = 30) {
    return requestJson<ReplyReceiptResponse>(
      `/api/v1/growth/reply-receipt?window_days=${windowDays}`,
      { token }
    );
  },

  getReplyReceiptSvgUrl(windowDays = 30) {
    return `${API_BASE}/api/v1/growth/reply-receipt/card.svg?window_days=${windowDays}`;
  },

  getTailoredResumePreviewUrl(companyName?: string) {
    const params = new URLSearchParams();
    if (companyName) params.set("company_name", companyName);
    const qs = params.toString();
    return `${API_BASE}/api/v1/dashboard/resume/tailor-preview${qs ? `?${qs}` : ""}`;
  },

  getSlackInstallUrl(token: string | null) {
    return requestJson<{ install_url: string; state: string }>(
      "/api/v1/dashboard/channels/slack/install",
      { token }
    );
  },

  getBilling(token: string | null) {
    return requestJson<BillingSummaryResponse>("/api/v1/dashboard/billing", { token });
  },

  createCheckout(
    token: string | null,
    planTier: PlanTier,
    provider: "dodo" | "paddle" = "dodo"
  ) {
    return requestJson<{ checkout_url: string; session_id: string }>(
      "/api/v1/dashboard/billing/checkout",
      {
        method: "POST",
        token,
        body: JSON.stringify({ plan_tier: planTier, provider }),
      }
    );
  },
};
