"""Unit tests for LLM structured Proof-Card distillation and deduplication."""

from __future__ import annotations

import json

import httpx
import pytest

from app.domain.crawler import ExtractedDocument, LinkSourceKind
from app.domain.enums import ProofCategory
from app.domain.memory import deterministic_proof_id
from app.memory.distiller import (
    LLMProofCardDistiller,
    OpenAICompatibleJSONClient,
    ProofDistillationError,
)


class _StubJSONClient:
    def __init__(self, response_text: str) -> None:
        self._response_text = response_text
        self.last_user_prompt: str = ""

    async def complete_json(self, *, system_prompt: str, user_prompt: str) -> str:
        del system_prompt
        self.last_user_prompt = user_prompt
        return self._response_text


@pytest.mark.asyncio
async def test_distiller_parses_atomic_cards_and_deduplicates_within_batch() -> None:
    """LLMProofCardDistiller strips fences, validates ProofCards, and guards source_url hosts."""
    raw_json = """```json
    {
      "cards": [
        {
          "source_url": "https://alice.dev/projects/kv/",
          "category": "project",
          "headline": "Built a Bitcask-inspired key-value storage engine in Go",
          "concrete_details": "Append-only log, in-memory hash index, segment compaction",
          "tags": ["Go", "Storage", "go"]
        },
        {
          "source_url": "https://alice.dev/projects/kv",
          "category": "project",
          "headline": "Built a Bitcask-inspired key-value storage engine in Go",
          "concrete_details": "Duplicate card that should collapse",
          "tags": ["go"]
        },
        {
          "source_url": "https://hallucinated-other-site.com/fake",
          "category": "metric",
          "headline": "Cut API p99 latency from 420ms to 18ms",
          "concrete_details": "Replaced N+1 queries with batched pgvector lookups",
          "tags": ["Postgres", "Performance"]
        }
      ]
    }
    ```"""
    doc = ExtractedDocument(
        source_url="https://alice.dev",
        requested_url="https://alice.dev",
        extractor_name="jina_reader",
        source_kind=LinkSourceKind.WEB_PAGE,
        title="Alice Portfolio",
        markdown_content="Built Bitcask KV in Go. Cut API p99 latency from 420ms to 18ms.",
    )
    stub = _StubJSONClient(raw_json)
    distiller = LLMProofCardDistiller(stub)

    cards = await distiller.distill(doc, user_note="Highlight backend systems work", max_cards=5)
    assert "Highlight backend systems work" in stub.last_user_prompt
    assert len(cards) == 2

    assert cards[0].source_url == "https://alice.dev/projects/kv"
    assert cards[0].proof_id == deterministic_proof_id(
        "https://alice.dev/projects/kv",
        "Built a Bitcask-inspired key-value storage engine in Go",
    )
    assert cards[0].tags == ["go", "storage"]
    assert cards[0].category == ProofCategory.PROJECT

    # Cross-host hallucinated URL falls back safely to document.source_url.
    assert cards[1].source_url == "https://alice.dev"
    assert cards[1].category == ProofCategory.METRIC
    assert cards[1].tags == ["postgres", "performance"]


@pytest.mark.asyncio
async def test_distiller_raises_on_invalid_schema_and_openai_http_errors() -> None:
    """Invalid LLM outputs and missing credentials raise ProofDistillationError."""
    doc = ExtractedDocument(
        source_url="https://alice.dev",
        requested_url="https://alice.dev",
        extractor_name="jina_reader",
        source_kind=LinkSourceKind.WEB_PAGE,
        markdown_content="Some portfolio text",
    )

    bad_distiller = LLMProofCardDistiller(_StubJSONClient('{"cards": [{"category": "bogus"}]}'))
    with pytest.raises(ProofDistillationError):
        await bad_distiller.distill(doc)

    # Missing API key check
    no_key_client = OpenAICompatibleJSONClient(api_key=None)
    with pytest.raises(ProofDistillationError, match="OPENAI_API_KEY"):
        await no_key_client.complete_json(system_prompt="sys", user_prompt="usr")

    # HTTP error check via MockTransport
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate_limited"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = OpenAICompatibleJSONClient(api_key="sk-test", http_client=http_client)
        with pytest.raises(ProofDistillationError, match="HTTP 429"):
            await client.complete_json(system_prompt="sys", user_prompt="usr")

    # Happy-path OpenAICompatibleJSONClient
    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "cards": [
                                        {
                                            "category": "product_capability",
                                            "headline": "Ships SOC2-ready audit logs",
                                            "concrete_details": "Tamper-evident hash chain export",
                                            "tags": ["security", "compliance"],
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http_client:
        ok_distiller = LLMProofCardDistiller(
            OpenAICompatibleJSONClient(api_key="sk-test", http_client=http_client)
        )
        cards = await ok_distiller.distill(doc)
        assert len(cards) == 1
        assert cards[0].category == ProofCategory.PRODUCT_CAPABILITY
