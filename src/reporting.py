"""Institutional reporting, reproducible audit history, CSV export, and pure-Python PDF 1.4 writer."""

from __future__ import annotations

from collections import deque
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import threading
from typing import Any, Sequence

ENGINE_VERSION = "0.3.0"


@dataclass(frozen=True)
class AuditRecord:
    """Reproducible valuation snapshot stored in the audit trail."""

    audit_id: str
    timestamp_utc: str
    instrument_id: str
    valuation_date: str
    rounding_profile: str
    determinism_hash: str
    input_snapshot: dict[str, Any]
    output_summary: dict[str, Any]


class AuditHistoryStore:
    """Thread-safe bounded audit trail enabling calculation replay and compliance export."""

    def __init__(self, maxlen: int = 200) -> None:
        self._lock = threading.Lock()
        self._records: deque[AuditRecord] = deque(maxlen=maxlen)
        self._seq = 0

    def record(
        self,
        *,
        instrument_id: str,
        valuation_date: str,
        rounding_profile: str,
        determinism_hash: str,
        input_snapshot: dict[str, Any],
        output_summary: dict[str, Any],
    ) -> AuditRecord:
        with self._lock:
            self._seq += 1
            rec = AuditRecord(
                audit_id=f"AUD-{self._seq:05d}",
                timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                instrument_id=instrument_id,
                valuation_date=valuation_date,
                rounding_profile=rounding_profile,
                determinism_hash=determinism_hash,
                input_snapshot=input_snapshot,
                output_summary=output_summary,
            )
            self._records.appendleft(rec)
            return rec

    def list_records(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "audit_id": r.audit_id,
                    "timestamp_utc": r.timestamp_utc,
                    "instrument_id": r.instrument_id,
                    "valuation_date": r.valuation_date,
                    "rounding_profile": r.rounding_profile,
                    "determinism_hash": r.determinism_hash,
                    "output_summary": r.output_summary,
                }
                for r in list(self._records)[:limit]
            ]

    def get_record(self, audit_id: str) -> AuditRecord:
        with self._lock:
            for r in self._records:
                if r.audit_id == audit_id:
                    return r
        raise KeyError(f"Audit record '{audit_id}' not found")


GLOBAL_AUDIT_STORE = AuditHistoryStore()


def dicts_to_csv(rows: Sequence[dict[str, Any]], columns: Sequence[str] | None = None) -> str:
    """Serialize structured report rows to CSV string."""
    if not rows:
        return ""
    cols = list(columns) if columns else list(rows[0].keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def generate_pdf_report(title: str, lines: Sequence[str]) -> bytes:
    """Generate a valid, zero-dependency multi-page PDF 1.4 institutional report."""
    lines_per_page = 48
    pages_lines: list[list[str]] = []
    all_lines = [
        title,
        "=" * min(len(title), 82),
        f"Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')} | Engine v{ENGINE_VERSION}",
        "",
    ]
    all_lines.extend(str(ln)[:96] for ln in lines)

    for i in range(0, len(all_lines), lines_per_page):
        pages_lines.append(all_lines[i : i + lines_per_page])

    objects: list[bytes] = []
    page_ids = []
    next_id = 4
    page_entries: list[tuple[int, int, bytes]] = []
    for p_lines in pages_lines:
        stream_ops = ["BT", "/F1 9 Tf", "42 756 Td", "14 TL"]
        for idx, ln in enumerate(p_lines):
            escaped = _pdf_escape(ln)
            if idx == 0:
                stream_ops.append(f"({escaped}) Tj")
            else:
                stream_ops.append(f"T* ({escaped}) Tj")
        stream_ops.append("ET")
        stream_bytes = "\n".join(stream_ops).encode("latin-1", errors="replace")
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_ids.append(page_id)
        page_entries.append((page_id, content_id, stream_bytes))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [ {kids_str} ] /Count {len(page_ids)} >>\nendobj\n".encode("ascii"))
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n")

    for page_id, content_id, stream_bytes in page_entries:
        objects.append(
            f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>\nendobj\n".encode("ascii")
        )
        objects.append(
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)
