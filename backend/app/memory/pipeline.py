"""End-to-end Layer 2 link ingestion pipeline: crawl -> distill -> deduplicated upsert."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.crawler import (
    ExtractedDocument,
    InvalidSourceURLError,
    LinkIngestionResult,
    normalize_source_url,
)
from app.domain.memory import ProofCardSchema
from app.memory.crawlers import CrawlerRouter
from app.memory.distiller import (
    LLMProofCardDistiller,
    ProofCardDistiller,
    ProofDistillationError,
)
from app.memory.store import TenantMemoryStore

logger = get_logger(__name__)


class LinkIngestionPipeline:
    """Turns user URLs into deduplicated Layer 2 Proof Cards inside TenantMemoryStore."""

    def __init__(
        self,
        *,
        crawler: CrawlerRouter,
        distiller: ProofCardDistiller,
        memory_store: TenantMemoryStore,
        max_cards_per_document: int = 5,
        distill_concurrency: int = 3,
    ) -> None:
        self._crawler = crawler
        self._distiller = distiller
        self._memory = memory_store
        self._max_cards_per_document = max_cards_per_document
        self._distill_concurrency = max(1, distill_concurrency)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        memory_store: TenantMemoryStore,
        http_client: httpx.AsyncClient | None = None,
    ) -> LinkIngestionPipeline:
        """Construct LinkIngestionPipeline from application Settings."""
        crawler = CrawlerRouter.from_settings(settings, http_client=http_client)
        distiller = LLMProofCardDistiller.from_settings(settings, http_client=http_client)
        return cls(
            crawler=crawler,
            distiller=distiller,
            memory_store=memory_store,
        )

    async def ingest_url(
        self,
        *,
        user_id: str,
        url: str,
        user_note: str | None = None,
        multi_page: bool = False,
    ) -> LinkIngestionResult:
        """Crawl a single user URL, distill atomic Proof Cards, and upsert to Layer 2."""
        normalized_url = normalize_source_url(url)
        extractor_used, documents = await self._crawler.extract(
            normalized_url,
            multi_page=multi_page,
        )

        semaphore = asyncio.Semaphore(self._distill_concurrency)
        distillation_errors: list[Exception] = []

        async def _distill_doc(doc: ExtractedDocument) -> tuple[str, list[ProofCardSchema], bool]:
            async with semaphore:
                try:
                    distilled = await self._distiller.distill(
                        doc,
                        user_note=user_note,
                        max_cards=self._max_cards_per_document,
                    )
                    return doc.source_url, distilled, True
                except Exception as exc:
                    distillation_errors.append(exc)
                    logger.warning(
                        "document_distillation_failed",
                        user_id=user_id,
                        source_url=doc.source_url,
                        error_type=type(exc).__name__,
                    )
                    return doc.source_url, [], False

        outcomes = await asyncio.gather(*(_distill_doc(doc) for doc in documents))
        all_cards = [card for _, batch, ok in outcomes if ok for card in batch]
        succeeded_sources = {source_url for source_url, _, ok in outcomes if ok}

        if not all_cards and distillation_errors:
            first_err = distillation_errors[0]
            raise ProofDistillationError(
                f"Failed to distill Proof Cards from {normalized_url}: {first_err}"
            ) from first_err

        crawled_sources = (
            ({normalized_url} | succeeded_sources) if not distillation_errors else succeeded_sources
        )
        upserted, pruned = await self._memory.replace_proof_cards_for_source(
            user_id=user_id,
            source_urls=crawled_sources,
            cards=all_cards,
        )

        logger.info(
            "user_link_ingested",
            user_id=user_id,
            url=normalized_url,
            extractor=extractor_used,
            documents=len(documents),
            cards_upserted=len(upserted),
            cards_pruned=pruned,
        )

        return LinkIngestionResult(
            requested_url=url,
            normalized_url=normalized_url,
            extractor_used=extractor_used,
            documents_extracted=len(documents),
            cards_upserted=upserted,
            cards_pruned=pruned,
            crawled_at=datetime.now(UTC),
        )

    async def ingest_urls(
        self,
        *,
        user_id: str,
        urls: list[str],
        user_note: str | None = None,
        multi_page: bool = False,
        ignore_errors: bool = False,
    ) -> list[LinkIngestionResult]:
        """Deduplicate and ingest multiple URLs sequentially for a user."""
        seen_normalized: set[str] = set()
        results: list[LinkIngestionResult] = []

        for raw_url in urls:
            try:
                normalized = normalize_source_url(raw_url)
            except InvalidSourceURLError:
                if ignore_errors:
                    logger.warning("invalid_user_link_skipped", user_id=user_id, raw_url=raw_url)
                    continue
                raise

            if normalized in seen_normalized:
                continue
            seen_normalized.add(normalized)

            try:
                result = await self.ingest_url(
                    user_id=user_id,
                    url=normalized,
                    user_note=user_note,
                    multi_page=multi_page,
                )
                results.append(result)
            except Exception as exc:
                if not ignore_errors:
                    raise
                logger.warning(
                    "bulk_link_ingestion_failed",
                    user_id=user_id,
                    url=normalized,
                    error_type=type(exc).__name__,
                )

        return results
