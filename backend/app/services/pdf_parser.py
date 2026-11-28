"""PDF resume and document text extraction service powered by pypdf."""

from __future__ import annotations

import asyncio
import io
import re

from pypdf import PdfReader

_DEFAULT_MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MB


class PDFExtractionError(RuntimeError):
    """Raised when a PDF payload cannot be parsed or yields no extractable text."""


class PDFParserService:
    """Extracts clean, bounded plain text from uploaded PDF bytes."""

    def __init__(
        self,
        *,
        max_bytes: int = _DEFAULT_MAX_PDF_BYTES,
        max_pages: int = 25,
        max_chars: int = 40_000,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_pages = max_pages
        self._max_chars = max_chars

    def extract_text_sync(self, pdf_bytes: bytes) -> str:
        """Synchronously parse PDF bytes into normalized plain text."""
        if not pdf_bytes:
            raise PDFExtractionError("PDF payload is empty.")
        if len(pdf_bytes) > self._max_bytes:
            raise PDFExtractionError(
                f"PDF payload ({len(pdf_bytes)} bytes) exceeds max limit ({self._max_bytes})."
            )

        try:
            reader = PdfReader(io.BytesIO(pdf_bytes))
            if reader.is_encrypted:
                # Attempt empty-password decryption for read-restricted resumes.
                decrypt_result = reader.decrypt("")
                if decrypt_result == 0:
                    raise PDFExtractionError("PDF is password-protected.")
        except PDFExtractionError:
            raise
        except Exception as exc:
            raise PDFExtractionError(f"Invalid or corrupted PDF: {type(exc).__name__}") from exc

        pages_text: list[str] = []
        for page in reader.pages[: self._max_pages]:
            try:
                raw_text = page.extract_text() or ""
            except Exception as exc:
                raise PDFExtractionError(
                    f"Failed extracting PDF page text: {type(exc).__name__}"
                ) from exc
            cleaned = re.sub(r"[ \t]+", " ", raw_text.replace("\x00", "")).strip()
            if cleaned:
                pages_text.append(cleaned)

        combined = "\n\n".join(pages_text).strip()
        if not combined:
            raise PDFExtractionError("No extractable text found in PDF.")

        if len(combined) > self._max_chars:
            return combined[: self._max_chars].rstrip()
        return combined

    async def extract_text(self, pdf_bytes: bytes) -> str:
        """Extract PDF text off the event loop via asyncio.to_thread."""
        return await asyncio.to_thread(self.extract_text_sync, pdf_bytes)
