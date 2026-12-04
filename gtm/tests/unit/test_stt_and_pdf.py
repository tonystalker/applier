"""Unit tests for Groq Whisper STT (.ogg direct) and pypdf PDF extraction."""

from __future__ import annotations

import io
import json
import zlib

import httpx
import pytest
from pypdf import PdfWriter

from app.services.pdf_parser import PDFExtractionError, PDFParserService
from app.services.stt import GroqWhisperSTTService, STTTranscriptionError


def build_minimal_pdf(pages_text: list[str]) -> bytes:
    """Construct a valid multi-page PDF byte stream containing literal ASCII text."""
    objects: list[bytes] = []
    page_ids: list[int] = []

    # Object 1: Catalog, Object 2: Pages, Object 3: Font
    font_obj_id = 3
    next_id = 4

    page_entries: list[tuple[int, int, str]] = []
    for text in pages_text:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_ids.append(page_id)
        page_entries.append((page_id, content_id, text))

    kids_refs = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_refs}] /Count {len(page_ids)} >>\nendobj\n".encode()
    )
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    for page_id, content_id, text in page_entries:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_str = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET"
        stream_bytes = stream_str.encode("latin-1")
        page_obj = (
            f"{page_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_obj_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>\nendobj\n"
        ).encode()
        content_obj = (
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode()
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )
        objects.append(page_obj)
        objects.append(content_obj)

    header = b"%PDF-1.4\n"
    body_parts = [header]
    offsets: list[int] = [0]
    current_offset = len(header)
    for obj in objects:
        offsets.append(current_offset)
        body_parts.append(obj)
        current_offset += len(obj)

    xref_offset = current_offset
    xref_lines = [f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()]
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n".encode())

    trailer = (
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    return b"".join([*body_parts, *xref_lines, trailer])


@pytest.mark.asyncio
async def test_groq_stt_transcribes_native_ogg_bytes() -> None:
    """GroqWhisperSTTService sends raw .ogg audio directly to whisper-large-v3-turbo."""
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = request.content
        return httpx.Response(
            200,
            json={"text": "  Keep emails under 4 lines and mention my Go KV engine.  "},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stt = GroqWhisperSTTService(
            api_key="gsk_test_key",
            model="whisper-large-v3-turbo",
            http_client=client,
        )
        transcript = await stt.transcribe(b"OggS-fake-opus-payload", filename="voice.ogg")

    assert transcript == "Keep emails under 4 lines and mention my Go KV engine."
    assert captured["url"] == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert captured["auth"] == "Bearer gsk_test_key"
    assert b"whisper-large-v3-turbo" in bytes(captured["body"])  # type: ignore[arg-type]
    assert b"OggS-fake-opus-payload" in bytes(captured["body"])  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_groq_stt_error_paths() -> None:
    """Missing key, empty bytes, oversized payloads, and HTTP errors raise STTTranscriptionError."""
    stt_no_key = GroqWhisperSTTService(api_key=None)
    with pytest.raises(STTTranscriptionError, match="GROQ_API_KEY"):
        await stt_no_key.transcribe(b"abc")

    stt = GroqWhisperSTTService(api_key="gsk_test", max_bytes=4)
    with pytest.raises(STTTranscriptionError, match="empty"):
        await stt.transcribe(b"")
    with pytest.raises(STTTranscriptionError, match="max limit"):
        await stt.transcribe(b"12345")

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, content=json.dumps({"error": "upstream"}).encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
        stt_http = GroqWhisperSTTService(api_key="gsk_test", http_client=client)
        with pytest.raises(STTTranscriptionError, match="HTTP 502"):
            await stt_http.transcribe(b"ogg-bytes")


@pytest.mark.asyncio
async def test_pdf_parser_extracts_multipage_text_and_rejects_bad_inputs() -> None:
    """PDFParserService extracts normalized multi-page text and rejects empty/corrupt PDFs."""
    parser = PDFParserService()
    pdf_bytes = build_minimal_pdf(
        [
            "Alice Engineer - Distributed Systems",
            "Built Bitcask Go KV Engine 80k ops/sec",
        ]
    )
    text = await parser.extract_text(pdf_bytes)
    assert "Alice Engineer - Distributed Systems" in text
    assert "Built Bitcask Go KV Engine 80k ops/sec" in text

    with pytest.raises(PDFExtractionError, match="empty"):
        await parser.extract_text(b"")

    with pytest.raises(PDFExtractionError, match="corrupted"):
        await parser.extract_text(b"not-a-pdf-file")

    blank_pdf = build_minimal_pdf(["   "])
    with pytest.raises(PDFExtractionError, match="No extractable text"):
        await parser.extract_text(blank_pdf)


@pytest.mark.asyncio
async def test_pdf_parser_handles_flate_compressed_streams_and_encrypted_pdfs() -> None:
    """PDFParserService reads FlateDecode streams and rejects password-locked PDFs."""
    # Build a FlateDecode compressed stream PDF (real-world PDFs use compressed streams).
    raw_stream = zlib.compress(b"BT /F1 12 Tf 72 720 Td (Compressed Resume - Zurich / EU) Tj ET")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [4 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        (
            f"5 0 obj\n<< /Length {len(raw_stream)} /Filter /FlateDecode >>\nstream\n".encode()
            + raw_stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    header = b"%PDF-1.4\n"
    parts = [header]
    offsets = [0]
    cursor = len(header)
    for obj in objs:
        offsets.append(cursor)
        parts.append(obj)
        cursor += len(obj)
    xref = [f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()]
    xref.extend(f"{off:010d} 00000 n \n".encode() for off in offsets[1:])
    trailer = (
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{cursor}\n%%EOF\n"
    ).encode()
    compressed_pdf = b"".join([*parts, *xref, trailer])

    parser = PDFParserService()
    extracted = await parser.extract_text(compressed_pdf)
    assert "Compressed Resume - Zurich / EU" in extracted

    # Password-protected PDF raises PDFExtractionError
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.encrypt("hunter2")
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(PDFExtractionError, match="password-protected"):
        await parser.extract_text(buf.getvalue())
