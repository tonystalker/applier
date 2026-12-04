"""Integration tests for tenant isolation, slot-overwrite rules, ledger, and 3-layer memory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.store.memory import InMemoryStore
from pgvector.sqlalchemy import Vector
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.db.base import Base
from app.db.models import UserRule
from app.db.repositories import (
    ApplicationLedgerRepository,
    OAuthCredentialRepository,
    SharedStartupRepository,
    TenantAccessError,
    UserRuleRepository,
    WorkspaceRepository,
)
from app.domain.enums import (
    EmailThreadStatus,
    EmployeeBand,
    LeadStatus,
    OAuthProvider,
    ProofCategory,
    RuleCategory,
    VerificationStatus,
    WorkspaceMode,
)
from app.domain.memory import ProofCardSchema, UserProfileSchema, deterministic_proof_id
from app.memory.store import (
    TenantMemoryStore,
    profile_namespace,
    proof_points_namespace,
    to_psycopg_dsn,
)


@compiles(Vector, "sqlite")
def _compile_pgvector_for_sqlite(_element: object, _compiler: object, **_kw: object) -> str:
    """Allow PostgreSQL pgvector columns to compile inside in-memory SQLite tests."""
    return "TEXT"


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Provide an isolated in-memory async SQLAlchemy session with all Part 2 tables."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session

    await engine.dispose()


@pytest.mark.asyncio
async def test_tenant_isolation_across_workspaces_and_ledger(db_session: AsyncSession) -> None:
    """Tenants cannot access, mutate, or query another tenant's workspace, leads, or threads."""
    ws_repo = WorkspaceRepository(db_session)
    rule_repo = UserRuleRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)

    user_a, ws_a = await ws_repo.create_user_with_default_workspace(
        email="alice@example.com",
        full_name="Alice",
        mode=WorkspaceMode.JOB_HUNT,
    )
    user_b, ws_b = await ws_repo.create_user_with_default_workspace(
        email="bob@example.com",
        full_name="Bob",
        mode=WorkspaceMode.PRODUCT_MARKETING,
    )

    with pytest.raises(TenantAccessError):
        await ws_repo.get_workspace(user_b.id, ws_a.id)

    with pytest.raises(TenantAccessError):
        await rule_repo.upsert_rule(
            user_id=user_b.id,
            workspace_id=ws_a.id,
            category=RuleCategory.TONE,
            rule_value="hijacked",
        )

    startup = await startup_repo.upsert_startup(
        domain="acme-storage.dev",
        company_name="Acme Storage",
        website_url="https://acme-storage.dev",
        employee_band=EmployeeBand.BAND_1_30,
    )
    contact = await startup_repo.upsert_contact(
        startup_id=startup.id,
        full_name="Jane Founder",
        contact_email="jane@acme-storage.dev",
        email_source="https://acme-storage.dev/about",
        verification_status=VerificationStatus.VERIFIED,
    )

    lead_a = await ledger_repo.create_lead(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        startup_id=startup.id,
        contact_id=contact.id,
        match_score=0.92,
        match_reason="Go storage engine match",
    )

    assert (
        await ledger_repo.get_lead(user_id=user_b.id, workspace_id=ws_a.id, lead_id=lead_a.id)
        is None
    )

    with pytest.raises(TenantAccessError):
        await ledger_repo.record_sent_email(
            user_id=user_b.id,
            workspace_id=ws_b.id,
            lead_id=lead_a.id,
            startup_id=startup.id,
            contact_email=contact.contact_email,
            gmail_thread_id="gmail_t_1",
            gmail_message_id="gmail_m_1",
            rfc_message_id_header="<msg1@mail.gmail.com>",
            subject="Unauthorized",
            plain_body="Should fail",
            proof_points_used=["proof_1"],
        )

    await ledger_repo.record_sent_email(
        user_id=user_a.id,
        workspace_id=ws_a.id,
        lead_id=lead_a.id,
        startup_id=startup.id,
        contact_email=contact.contact_email,
        gmail_thread_id="gmail_t_a1",
        gmail_message_id="gmail_m_a1",
        rfc_message_id_header="<msga1@mail.gmail.com>",
        subject="Built a Bitcask KV engine in Go",
        plain_body="Hi Jane, ...",
        proof_points_used=["proof_go_kv"],
    )

    rows_a = await ledger_repo.query_applications(
        user_id=user_a.id, workspace_id=ws_a.id, company="acme"
    )
    rows_b = await ledger_repo.query_applications(user_id=user_b.id, workspace_id=ws_b.id)
    assert len(rows_a) == 1
    assert rows_a[0][1].company_name == "Acme Storage"
    assert rows_b == []


@pytest.mark.asyncio
async def test_user_rules_slot_overwrite_semantics(db_session: AsyncSession) -> None:
    """Updating a rule category overwrites the existing row in-place with zero bloat."""
    ws_repo = WorkspaceRepository(db_session)
    rule_repo = UserRuleRepository(db_session)
    user, ws = await ws_repo.create_user_with_default_workspace(email="rules@example.com")

    await rule_repo.upsert_rule(
        user_id=user.id,
        workspace_id=ws.id,
        category=RuleCategory.LENGTH,
        rule_value="keep emails under 6 lines",
    )
    await rule_repo.upsert_rule(
        user_id=user.id,
        workspace_id=ws.id,
        category=RuleCategory.LENGTH,
        rule_value="keep emails under 4 lines",
    )
    await rule_repo.upsert_rule(
        user_id=user.id,
        workspace_id=ws.id,
        category=RuleCategory.EXCLUSIONS,
        rule_value="never mention Meta or BigCo",
    )

    rules = await rule_repo.get_rules(user_id=user.id, workspace_id=ws.id)
    assert rules == {
        RuleCategory.LENGTH: "keep emails under 4 lines",
        RuleCategory.EXCLUSIONS: "never mention Meta or BigCo",
    }

    total_rows = await db_session.scalar(
        select(func.count(UserRule.id)).where(UserRule.workspace_id == ws.id)
    )
    assert total_rows == 2

    deleted = await rule_repo.delete_rule(
        user_id=user.id, workspace_id=ws.id, category=RuleCategory.EXCLUSIONS
    )
    assert deleted is True
    assert await rule_repo.get_rules(user_id=user.id, workspace_id=ws.id) == {
        RuleCategory.LENGTH: "keep emails under 4 lines"
    }


@pytest.mark.asyncio
async def test_oauth_credentials_encrypted_at_rest(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    """OAuth refresh tokens are stored as Fernet ciphertext and decrypted on demand."""
    ws_repo = WorkspaceRepository(db_session)
    cipher = TokenCipher.from_settings(test_settings)
    oauth_repo = OAuthCredentialRepository(db_session, cipher)

    user, _ = await ws_repo.create_user_with_default_workspace(email="oauth@example.com")
    raw_refresh = "1//0gSecretGmailRefreshToken"

    cred = await oauth_repo.upsert_credential(
        user_id=user.id,
        provider=OAuthProvider.GOOGLE_GMAIL,
        account_email="oauth@example.com",
        refresh_token=raw_refresh,
        scopes=["https://www.googleapis.com/auth/gmail.modify"],
    )
    assert cred.encrypted_refresh_token != raw_refresh
    assert raw_refresh not in cred.encrypted_refresh_token

    decrypted = await oauth_repo.get_decrypted_refresh_token(
        user_id=user.id,
        provider=OAuthProvider.GOOGLE_GMAIL,
        account_email="oauth@example.com",
    )
    assert decrypted == raw_refresh


@pytest.mark.asyncio
async def test_shared_cache_bounce_and_14_day_saturation_window(db_session: AsyncSession) -> None:
    """Bounced contacts flag globally and 14-day saturation log excludes expired matches."""
    ws_repo = WorkspaceRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)

    user_1, ws_1 = await ws_repo.create_user_with_default_workspace(email="u1@example.com")
    user_2, ws_2 = await ws_repo.create_user_with_default_workspace(email="u2@example.com")

    startup = await startup_repo.upsert_startup(
        domain="vectorlabs.ai",
        company_name="VectorLabs",
        website_url="https://vectorlabs.ai",
    )
    contact = await startup_repo.upsert_contact(
        startup_id=startup.id,
        full_name="Sam CTO",
        contact_email="sam@vectorlabs.ai",
        email_source="https://vectorlabs.ai/team",
    )

    lead_1 = await ledger_repo.create_lead(
        user_id=user_1.id, workspace_id=ws_1.id, startup_id=startup.id, contact_id=contact.id
    )
    lead_2 = await ledger_repo.create_lead(
        user_id=user_2.id, workspace_id=ws_2.id, startup_id=startup.id, contact_id=contact.id
    )

    # One match 20 days ago (expired outside 14-day window) and one recent match today.
    await startup_repo.record_founder_match(
        contact_id=contact.id,
        contact_email=contact.contact_email,
        user_id=user_1.id,
        lead_id=lead_1.id,
        matched_at=datetime.now(UTC) - timedelta(days=20),
    )
    await startup_repo.record_founder_match(
        contact_id=contact.id,
        contact_email=contact.contact_email,
        user_id=user_2.id,
        lead_id=lead_2.id,
        matched_at=datetime.now(UTC) - timedelta(days=2),
    )

    recent_count = await startup_repo.count_recent_founder_matches(
        "sam@vectorlabs.ai", window_days=14
    )
    assert recent_count == 1

    assert await startup_repo.mark_contact_bounced("sam@vectorlabs.ai") is True
    await db_session.refresh(contact)
    assert contact.is_bounced is True
    assert contact.verification_status == VerificationStatus.INVALID.value


@pytest.mark.asyncio
async def test_application_ledger_followup_proof_dedup(db_session: AsyncSession) -> None:
    """Layer 3 tracks sequence steps, deduplicates proof_points_used, and transitions Lead."""
    ws_repo = WorkspaceRepository(db_session)
    startup_repo = SharedStartupRepository(db_session)
    ledger_repo = ApplicationLedgerRepository(db_session)

    user, ws = await ws_repo.create_user_with_default_workspace(email="ledger@example.com")
    startup = await startup_repo.upsert_startup(
        domain="fastdb.io", company_name="FastDB", website_url="https://fastdb.io"
    )
    lead = await ledger_repo.create_lead(
        user_id=user.id,
        workspace_id=ws.id,
        startup_id=startup.id,
        status=LeadStatus.DRAFT_READY,
    )

    thread, email_0 = await ledger_repo.record_sent_email(
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        contact_email="founder@fastdb.io",
        gmail_thread_id="t_100",
        gmail_message_id="m_100",
        rfc_message_id_header="<m100@gmail.com>",
        subject="FastDB storage",
        plain_body="Initial outreach",
        proof_points_used=["proof_1"],
        next_followup_at=datetime.now(UTC) + timedelta(days=3),
    )
    assert email_0.sequence_step == 0
    assert lead.status == LeadStatus.SENT.value
    assert thread.status == EmailThreadStatus.ACTIVE.value

    thread, email_1 = await ledger_repo.record_sent_email(
        user_id=user.id,
        workspace_id=ws.id,
        lead_id=lead.id,
        startup_id=startup.id,
        contact_email="founder@fastdb.io",
        gmail_thread_id="t_100",
        gmail_message_id="m_101",
        rfc_message_id_header="<m101@gmail.com>",
        subject="Re: FastDB storage",
        plain_body="Follow-up with fresh proof",
        proof_points_used=["proof_1", "proof_2"],
    )
    assert email_1.sequence_step == 1
    assert thread.followup_step == 1
    assert thread.proof_points_used == ["proof_1", "proof_2"]


@pytest.mark.asyncio
async def test_langgraph_tenant_memory_store_isolation_and_upsert() -> None:
    """TenantMemoryStore isolates namespaces by user/workspace and deduplicates Proof Cards."""
    raw_store = InMemoryStore()
    memory = TenantMemoryStore(raw_store)

    assert profile_namespace("u1", "w1") == ("users", "u1", "workspaces", "w1", "profile")
    assert proof_points_namespace("u1") == ("users", "u1", "proof_points")
    assert (
        to_psycopg_dsn("postgresql+psycopg://user:pass@localhost:5432/db")
        == "postgresql://user:pass@localhost:5432/db"
    )

    profile_v1 = UserProfileSchema(full_name="Alice", daily_cap=10)
    profile_v2 = UserProfileSchema(full_name="Alice", daily_cap=15, sign_off="Best,\nAlice")
    await memory.save_profile(user_id="u1", workspace_id="w1", profile=profile_v1)
    await memory.save_profile(user_id="u1", workspace_id="w1", profile=profile_v2)

    loaded_u1 = await memory.get_profile(user_id="u1", workspace_id="w1")
    loaded_u2 = await memory.get_profile(user_id="u2", workspace_id="w2")
    assert loaded_u1.daily_cap == 15
    assert loaded_u1.sign_off == "Best,\nAlice"
    assert loaded_u2.full_name is None

    pid = deterministic_proof_id("https://github.com/alice/kv", "Bitcask KV")
    card_v1 = ProofCardSchema(
        proof_id=pid,
        source_url="https://github.com/alice/kv",
        category=ProofCategory.PROJECT,
        headline="Bitcask KV",
        concrete_details="Initial details",
        tags=["go"],
    )
    card_v2 = ProofCardSchema(
        proof_id=pid,
        source_url="https://github.com/alice/kv",
        category=ProofCategory.PROJECT,
        headline="Bitcask KV",
        concrete_details="Updated benchmark: 80k ops/sec",
        tags=["go", "storage"],
    )

    await memory.upsert_proof_card(user_id="u1", card=card_v1)
    await memory.upsert_proof_card(user_id="u1", card=card_v2)

    u1_cards = await memory.list_proof_cards(user_id="u1")
    u2_cards = await memory.list_proof_cards(user_id="u2")
    assert len(u1_cards) == 1
    assert u1_cards[0].concrete_details == "Updated benchmark: 80k ops/sec"
    assert u2_cards == []

    assert await memory.delete_proof_card(user_id="u1", proof_id=pid) is True
    assert await memory.list_proof_cards(user_id="u1") == []
