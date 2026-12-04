"""Conversational LangGraph agent for voice/text onboarding, rule replacement, and recall."""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any, TypedDict

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.store.base import BaseStore
from pydantic import SecretStr

from app.agents.context import build_tenant_runnable_config, extract_tenant_context
from app.agents.profile_manager import AsyncSessionProvider, ProfilePersistenceService
from app.agents.tools import (
    EmbeddingClient,
    OpenAICompatibleEmbeddingClient,
    build_agent_tools,
)
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repositories import WorkspaceRepository
from app.domain.agent import (
    AgentTurnResult,
    OnboardingAssessment,
    assess_onboarding_completeness,
)
from app.domain.channels import MergedTurn, OutboundCard
from app.domain.enums import WorkspaceMode
from app.domain.memory import UserProfileSchema
from app.memory.pipeline import LinkIngestionPipeline
from app.memory.store import TenantMemoryStore

logger = get_logger(__name__)


class ConversationalAgentState(TypedDict):
    """LangGraph state for multi-turn conversational onboarding and memory recall."""

    messages: Annotated[list[AnyMessage], add_messages]
    confirmation_echoes: list[str]
    ingested_urls: list[str]
    onboarding_status: dict[str, Any] | None


def build_conversational_system_prompt(
    *,
    profile: UserProfileSchema,
    onboarding: OnboardingAssessment,
    proof_card_count: int,
) -> str:
    """Build a compact canonical system prompt with zero overwritten rule bloat."""
    rules_lines = [
        f"  - {cat.value}: {val}"
        for cat, val in sorted(profile.writing_rules.items(), key=lambda item: item[0].value)
    ]
    links_lines = [
        f"  - {slot}: {url}"
        for slot, url in sorted(profile.active_links.items(), key=lambda item: item[0])
    ]

    roles_str = ", ".join(profile.target_roles) if profile.target_roles else "(not set)"
    locs_str = (
        ", ".join(profile.preferred_locations) if profile.preferred_locations else "(not set)"
    )
    excl_co_str = ", ".join(profile.excluded_companies) if profile.excluded_companies else "(none)"
    excl_ind_str = (
        ", ".join(profile.excluded_industries) if profile.excluded_industries else "(none)"
    )

    yrs_str = (
        str(profile.years_of_experience) if profile.years_of_experience is not None else "(not set)"
    )
    sen_str = profile.seniority_level.value if profile.seniority_level else "(not set)"
    is_marketing = profile.workspace_mode == WorkspaceMode.PRODUCT_MARKETING
    canonical_lines = [
        f"- Workspace Mode: {profile.workspace_mode.value}",
        f"- Full Name: {profile.full_name or '(not set)'}",
    ]
    if not is_marketing:
        canonical_lines.extend(
            [
                f"- Years of Experience: {yrs_str}",
                f"- Seniority Level: {sen_str}",
            ]
        )
    canonical_lines.extend(
        [
            f"- {'Target Buyer Personas / ICP' if is_marketing else 'Target Roles'}: {roles_str}",
            f"- {'Target Regions' if is_marketing else 'Preferred Locations'}: {locs_str}",
            f"- Excluded Companies: {excl_co_str}",
            f"- Excluded Industries: {excl_ind_str}",
            f"- Sign-Off: {profile.sign_off or '(not set)'}",
            f"- Daily Cap: {profile.daily_cap} | Timezone: {profile.timezone}",
        ]
    )
    if is_marketing:
        canonical_lines.extend(
            [
                f"- Value Proposition: {profile.value_proposition or '(not set)'}",
                f"- Product One-Pager Summary: {profile.resume_summary or '(not set)'}",
            ]
        )
    else:
        canonical_lines.append(f"- Resume Summary: {profile.resume_summary or '(not set)'}")
    canonical_lines.append(f"- Stored Layer 2 Proof Cards: {proof_card_count}")
    if links_lines:
        canonical_lines.append("- Active Links:\n" + "\n".join(links_lines))
    else:
        canonical_lines.append("- Active Links: (none)")

    if rules_lines:
        canonical_lines.append(
            "- Active Writing Rules (overwrite-only):\n" + "\n".join(rules_lines)
        )
    else:
        canonical_lines.append("- Active Writing Rules: (none)")

    onboarding_block = (
        "Onboarding Status: COMPLETE."
        if onboarding.is_complete
        else (
            f"Onboarding Status: {int(onboarding.completion_ratio * 100)}% complete. "
            f"Missing: {', '.join(f.value for f in onboarding.missing_fields)}.\n"
            f"Suggested concise 1-3 line follow-up:\n{onboarding.next_prompt}"
        )
    )

    return (
        "You are an autonomous voice-first outreach assistant helping the user onboard, "
        "manage outreach rules, ingest proof links, and recall past applications.\n\n"
        "Current Canonical Layer 1 State:\n"
        + "\n".join(canonical_lines)
        + "\n\n"
        + onboarding_block
        + "\n\nOperating Rules:\n"
        "1. Operational & Semantic Recall: Call `query_applications` whenever asked about past "
        "applications, companies emailed, replies, or pitch topics. Never guess or fabricate.\n"
        "2. Link Ingestion: Call `ingest_user_link` whenever the user shares a URL (GitHub, "
        "portfolio, product site, docs, LinkedIn) so Proof Cards are distilled into Layer 2.\n"
        "3. Rules That Replace: Call `update_profile_tool` whenever the user sets or changes "
        "years of experience, seniority level, target roles/ICP, locations, exclusions, "
        "resume/product summary, daily cap, workspace mode, sign-off, or writing rules "
        "(tone, length, exclusions, cta_style, attach_resume_pdf). New values overwrite old "
        "slots in-place.\n"
        "4. Layer 2 Knowledge Inspection/Pruning: Call `search_memory_tool` when the user asks "
        "what projects/proofs you remember or wants to remove/prune an outdated proof card.\n"
        "5. Mandatory 1-Line Confirmation Echo: Whenever `update_profile_tool` or proof pruning "
        "returns `confirmation_echoes`, ALWAYS include each 1-line confirmation echo verbatim at "
        "the top of your response.\n"
        "6. Concise Onboarding Follow-Up: When onboarding is incomplete, keep replies crisp and "
        "end with a natural 1-3 line question asking for the next missing onboarding detail."
    )


def trim_conversation_history(
    messages: list[AnyMessage],
    *,
    max_messages: int,
) -> list[AnyMessage]:
    """Keep recent messages without splitting AIMessage(tool_calls) from ToolMessages."""
    if max_messages <= 0 or len(messages) <= max_messages:
        return list(messages)

    raw_start = len(messages) - max_messages
    start_idx = raw_start
    while start_idx < len(messages) and isinstance(messages[start_idx], ToolMessage):
        start_idx += 1
    if start_idx < len(messages):
        return list(messages[start_idx:])

    # Tail consists of ToolMessages from an active tool-call turn; walk backward
    # to include the owning AIMessage(tool_calls) so provider message order stays valid.
    back_idx = raw_start - 1
    while back_idx >= 0 and isinstance(messages[back_idx], ToolMessage):
        back_idx -= 1
    if back_idx >= 0 and isinstance(messages[back_idx], AIMessage):
        return list(messages[back_idx:])
    return []


def _current_turn_messages(messages: list[AnyMessage]) -> list[AnyMessage]:
    last_human_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], HumanMessage):
            last_human_idx = idx
            break
    if last_human_idx == -1:
        return list(messages)
    return list(messages[last_human_idx + 1 :])


def _extract_turn_tool_metadata(
    turn_messages: list[AnyMessage],
) -> tuple[list[str], list[str], bool]:
    echoes: list[str] = []
    seen_echoes: set[str] = set()
    ingested_urls: list[str] = []
    seen_urls: set[str] = set()
    had_profile_or_link_mutation = False

    for msg in turn_messages:
        if not isinstance(msg, ToolMessage):
            continue
        raw_content = msg.content if isinstance(msg.content, str) else ""
        if not raw_content.strip().startswith("{"):
            continue
        try:
            payload = json.loads(raw_content)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue

        if msg.name in {"update_profile_tool", "ingest_user_link"}:
            had_profile_or_link_mutation = True

        for echo in payload.get("confirmation_echoes") or []:
            echo_str = str(echo).strip()
            if echo_str and echo_str not in seen_echoes:
                seen_echoes.add(echo_str)
                echoes.append(echo_str)

        norm_url = payload.get("normalized_url")
        if payload.get("status") == "ingested" and isinstance(norm_url, str):
            cleaned_url = norm_url.strip()
            if cleaned_url and cleaned_url not in seen_urls:
                seen_urls.add(cleaned_url)
                ingested_urls.append(cleaned_url)

    return echoes, ingested_urls, had_profile_or_link_mutation


def _message_text(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return str(content)


def build_conversational_graph(
    *,
    model: BaseChatModel,
    tools: list[StructuredTool],
    persistence: ProfilePersistenceService,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    store: BaseStore | None = None,
    max_history_messages: int = 30,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Build and compile the conversational onboarding & memory LangGraph workflow."""
    bound_model = model.bind_tools(tools)
    tool_node = ToolNode(tools)

    async def agent_node(
        state: ConversationalAgentState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        profile, _, proof_count = await persistence.load_state(ctx)
        onboarding = assess_onboarding_completeness(profile, proof_card_count=proof_count)
        system_prompt = build_conversational_system_prompt(
            profile=profile,
            onboarding=onboarding,
            proof_card_count=proof_count,
        )
        history = trim_conversation_history(
            list(state.get("messages") or []),
            max_messages=max_history_messages,
        )
        response = await bound_model.ainvoke(
            [SystemMessage(content=system_prompt), *history],
            config=config,
        )
        return {
            "messages": [response],
            "onboarding_status": onboarding.model_dump(mode="json"),
        }

    async def finalize_node(
        state: ConversationalAgentState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        ctx = extract_tenant_context(config)
        profile, _, proof_count = await persistence.load_state(ctx)
        onboarding = assess_onboarding_completeness(profile, proof_card_count=proof_count)

        all_messages = list(state.get("messages") or [])
        turn_msgs = _current_turn_messages(all_messages)
        echoes, ingested_urls, had_mutation = _extract_turn_tool_metadata(turn_msgs)

        last_msg = all_messages[-1] if all_messages else None
        updated_messages: list[AnyMessage] = []
        if isinstance(last_msg, AIMessage):
            reply_text = _message_text(last_msg).strip()
            missing_echoes = [e for e in echoes if e not in reply_text]
            if missing_echoes:
                echo_block = "\n".join(missing_echoes)
                reply_text = f"{echo_block}\n\n{reply_text}" if reply_text else echo_block

            if (
                not onboarding.is_complete
                and onboarding.next_prompt
                and had_mutation
                and "?" not in reply_text
            ):
                reply_text = (
                    f"{reply_text}\n\n{onboarding.next_prompt}"
                    if reply_text
                    else onboarding.next_prompt
                )

            if reply_text != _message_text(last_msg).strip():
                updated_messages = [last_msg.model_copy(update={"content": reply_text})]

        return {
            "messages": updated_messages,
            "confirmation_echoes": echoes,
            "ingested_urls": ingested_urls,
            "onboarding_status": onboarding.model_dump(mode="json"),
        }

    def route_after_agent(state: ConversationalAgentState) -> str:
        messages = state.get("messages") or []
        last_msg = messages[-1] if messages else None
        if isinstance(last_msg, AIMessage) and last_msg.tool_calls:
            return "tools"
        return "finalize"

    graph = StateGraph(ConversationalAgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)
    graph.add_node("finalize", finalize_node)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges(
        "agent",
        route_after_agent,
        {"tools": "tools", "finalize": "finalize"},
    )
    graph.add_edge("tools", "agent")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer, store=store)


class ConversationalMemoryAgent:
    """Application service orchestrating conversational onboarding, rules, and memory recall."""

    def __init__(
        self,
        *,
        model: BaseChatModel,
        raw_store: BaseStore,
        session_provider: AsyncSessionProvider,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        link_pipeline: LinkIngestionPipeline | None = None,
        embedding_client: EmbeddingClient | None = None,
        max_history_messages: int = 30,
        allowed_workspace_mode: WorkspaceMode | None = None,
    ) -> None:
        self._store = raw_store
        self._memory = TenantMemoryStore(raw_store)
        self._sessions = session_provider
        self._persistence = ProfilePersistenceService(
            memory_store=self._memory,
            session_provider=session_provider,
            allowed_workspace_mode=allowed_workspace_mode,
        )
        self._tools = build_agent_tools(
            raw_store=raw_store,
            memory_store=self._memory,
            session_provider=session_provider,
            persistence=self._persistence,
            link_pipeline=link_pipeline,
            embedding_client=embedding_client,
        )
        self._graph = build_conversational_graph(
            model=model,
            tools=self._tools,
            persistence=self._persistence,
            checkpointer=checkpointer,
            store=raw_store,
            max_history_messages=max_history_messages,
        )

    @property
    def tools(self) -> list[StructuredTool]:
        """Return the 4 bound LangGraph tools."""
        return list(self._tools)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        raw_store: BaseStore,
        session_provider: AsyncSessionProvider,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        link_pipeline: LinkIngestionPipeline | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> ConversationalMemoryAgent:
        """Instantiate ConversationalMemoryAgent from application Settings."""
        api_key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
        chat_model = ChatOpenAI(
            model_name=settings.agent_model,
            openai_api_key=SecretStr(api_key),
            openai_api_base=settings.openai_base_url,
            temperature=0.2,
            http_async_client=http_client,
        )
        embed_client = OpenAICompatibleEmbeddingClient.from_settings(
            settings,
            http_client=http_client,
        )
        return cls(
            model=chat_model,
            raw_store=raw_store,
            session_provider=session_provider,
            checkpointer=checkpointer,
            link_pipeline=link_pipeline,
            embedding_client=embed_client,
            max_history_messages=settings.agent_max_history_messages,
            allowed_workspace_mode=settings.allowed_workspace_mode,
        )

    async def chat(
        self,
        *,
        user_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        text: str,
        thread_id: str | None = None,
    ) -> AgentTurnResult:
        """Execute one conversational turn strictly scoped to (user_id, workspace_id)."""
        resolved_thread = thread_id or f"conv:{user_id}:{workspace_id}"
        config = build_tenant_runnable_config(
            user_id=user_id,
            workspace_id=workspace_id,
            thread_id=resolved_thread,
        )
        result_state = await self._graph.ainvoke(
            {
                "messages": [HumanMessage(content=text)],
                "confirmation_echoes": [],
                "ingested_urls": [],
                "onboarding_status": None,
            },
            config=config,
        )
        messages: list[AnyMessage] = list(result_state.get("messages") or [])
        reply_text = ""
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                reply_text = _message_text(msg).strip()
                break

        raw_onboarding = result_state.get("onboarding_status")
        onboarding = (
            OnboardingAssessment.model_validate(raw_onboarding)
            if isinstance(raw_onboarding, dict)
            else None
        )
        return AgentTurnResult(
            reply_text=reply_text or "Got it.",
            confirmation_echoes=list(result_state.get("confirmation_echoes") or []),
            onboarding=onboarding,
            ingested_urls=list(result_state.get("ingested_urls") or []),
        )

    async def handle_turn(self, turn: MergedTurn) -> OutboundCard:
        """Process a debounced MergedTurn from DebounceWorker and emit an OutboundCard."""
        user_uuid = uuid.UUID(turn.tenant_id)
        if turn.workspace_id:
            workspace_uuid = uuid.UUID(turn.workspace_id)
        else:
            async with self._sessions.acquire() as session:
                workspace = await WorkspaceRepository(session).get_default_workspace(user_uuid)
                workspace_uuid = workspace.id

        input_text = turn.combined_text.strip()
        if not input_text and turn.urls:
            input_text = "\n".join(turn.urls)
        if not input_text:
            if turn.has_pdf and turn.has_voice:
                input_text = "[User sent a PDF and a voice note, but neither had extractable text.]"
            elif turn.has_pdf:
                input_text = (
                    "[User uploaded a PDF attachment, but no readable text could be extracted.]"
                )
            elif turn.has_voice:
                input_text = "[User sent a voice note, but audio transcription was unavailable.]"
            else:
                input_text = "Hello"

        thread_id = f"conv:{user_uuid}:{workspace_uuid}:{turn.channel.value}:{turn.chat_id}"
        turn_result = await self.chat(
            user_id=user_uuid,
            workspace_id=workspace_uuid,
            text=input_text,
            thread_id=thread_id,
        )
        card = OutboundCard(
            channel=turn.channel,
            chat_id=turn.chat_id,
            thread_id=turn.thread_id,
            external_team_id=turn.external_team_id,
            body=turn_result.reply_text,
            metadata={
                "confirmation_echoes": turn_result.confirmation_echoes,
                "ingested_urls": turn_result.ingested_urls,
                "onboarding_complete": (
                    turn_result.onboarding.is_complete if turn_result.onboarding else None
                ),
            },
        )
        logger.info(
            "conversational_turn_completed",
            user_id=str(user_uuid),
            workspace_id=str(workspace_uuid),
            channel=turn.channel.value,
            echo_count=len(turn_result.confirmation_echoes),
            ingested_count=len(turn_result.ingested_urls),
        )
        return card
