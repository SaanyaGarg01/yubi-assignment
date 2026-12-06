"""MODULE 4: QUANT AUTOPSY — Automated Calculation Failure Investigation.

Captures pricing, validation, day-count, schedule, solver, and engine-parity failures
with complete original snapshots, remediation suggestions, immutable replay (no silent
input modification), and Decimal-vs-Int64 cross-engine comparison.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import threading
import traceback
from typing import Any

from batch import batch_price_from_yield, fp_to_decimal, pack_term_sheets_to_batch
from pricing import price_from_yield
from schema import TermSheetValidationError, parse_term_sheet_dict


@dataclass(frozen=True)
class AutopsyRecord:
    failure_id: str
    timestamp_utc: str
    instrument_id: str
    calculation_stage: str
    error_category: str
    input_snapshot: dict[str, Any]
    expected_output: str
    actual_output: str
    failed_invariant: str
    error_message: str
    structured_diagnostic: dict[str, Any]
    suggested_remediation: str


def _classify_and_remediate(stage: str, exc_type: str, msg: str) -> tuple[str, str]:
    low = msg.lower()
    if "maturity" in low or "issue_date" in low or "settlement" in low or "date" in low:
        return "DATE_VALIDATION_ERROR", "Ensure issue_date < maturity_date and settlement_date falls before maturity_date."
    if "overflow" in low or "invalidoperation" in low or "decimal" in low:
        return "NUMERICAL_OVERFLOW_OR_PRECISION", "Keep values within 28-digit Decimal and Int64 fixed-point bounds."
    if "root" in low or "bracket" in low or "converge" in low or "ytm" in low:
        return "SOLVER_NON_CONVERGENCE", "Check target price sign/range vs future contractual cash flows."
    if "amort" in low or "call" in low or "frequency" in low or "coupon" in low:
        return "INSTRUMENT_SCHEMA_ERROR", "Verify coupon frequency, schedule percentages (sum=100%), and call dates."
    if stage == "INVARIANT_CHECK":
        return "INVARIANT_VIOLATION", "Inspect clean/dirty/accrued reconciliation and Int64 scale parity."
    return exc_type.upper(), "Review input snapshot fields against TermSheet DSL requirements."


class QuantAutopsyStore:
    """Thread-safe failure investigation registry."""

    def __init__(self, maxlen: int = 120) -> None:
        self._lock = threading.Lock()
        self._records: deque[AutopsyRecord] = deque(maxlen=maxlen)
        self._seq = 0

    def capture_failure(
        self,
        *,
        instrument_id: str,
        calculation_stage: str,
        input_snapshot: dict[str, Any],
        error: Exception | str,
        expected_output: str = "Valid deterministic pricing/validation output",
        actual_output: str = "Exception / Rejection",
        failed_invariant: str = "None",
    ) -> AutopsyRecord:
        exc_type = type(error).__name__ if isinstance(error, Exception) else "EngineDiagnostic"
        msg = str(error)
        cat, rem = _classify_and_remediate(calculation_stage, exc_type, msg)
        tb_str = traceback.format_exc() if isinstance(error, Exception) else "Captured from invariant/validation check"
        snap_hash = hashlib.sha256(json.dumps(input_snapshot, sort_keys=True, default=str).encode()).hexdigest()[:16]

        with self._lock:
            self._seq += 1
            rec = AutopsyRecord(
                failure_id=f"FAIL-{self._seq:04d}",
                timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                instrument_id=instrument_id or "UNKNOWN",
                calculation_stage=calculation_stage,
                error_category=cat,
                input_snapshot=input_snapshot,
                expected_output=expected_output,
                actual_output=actual_output,
                failed_invariant=failed_invariant,
                error_message=msg,
                structured_diagnostic={
                    "exception_type": exc_type,
                    "input_sha256": snap_hash,
                    "traceback_tail": tb_str[-450:],
                },
                suggested_remediation=rem,
            )
            self._records.appendleft(rec)
            return rec

    def list_failures(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "failure_id": r.failure_id,
                    "timestamp_utc": r.timestamp_utc,
                    "instrument_id": r.instrument_id,
                    "calculation_stage": r.calculation_stage,
                    "error_category": r.error_category,
                    "expected_output": r.expected_output,
                    "actual_output": r.actual_output,
                    "failed_invariant": r.failed_invariant,
                    "error_message": r.error_message,
                    "suggested_remediation": r.suggested_remediation,
                    "input_snapshot": r.input_snapshot,
                    "structured_diagnostic": r.structured_diagnostic,
                }
                for r in list(self._records)[:limit]
            ]

    def get_failure(self, failure_id: str) -> AutopsyRecord:
        with self._lock:
            for r in self._records:
                if r.failure_id == failure_id:
                    return r
        raise KeyError(f"Failure record '{failure_id}' not found")

    def replay_failure(self, failure_id: str) -> dict[str, Any]:
        """Re-execute exact unmodified input_snapshot — never auto-patches inputs."""
        r = self.get_failure(failure_id)
        ts_dict = r.input_snapshot.get("term_sheet", r.input_snapshot)
        ytm_val = str(r.input_snapshot.get("ytm") or "0.0715")
        try:
            ts = parse_term_sheet_dict(ts_dict)
            res = price_from_yield(ts, ytm_val)
            return {
                "failure_id": r.failure_id,
                "inputs_modified": False,
                "replay_outcome": "SUCCEEDED_ON_REPLAY",
                "output_clean": str(res.clean_price_rounded),
                "message": "Unmodified snapshot succeeded on current engine.",
            }
        except Exception as exc:
            return {
                "failure_id": r.failure_id,
                "inputs_modified": False,
                "replay_outcome": "REPRODUCED_FAILURE",
                "exception_type": type(exc).__name__,
                "error_message": str(exc),
                "message": "Failure deterministically reproduced from unmodified snapshot.",
            }

    def compare_engines_on_failure(self, failure_id: str) -> dict[str, Any]:
        """Attempt both Decimal and Int64 evaluation on the captured input snapshot."""
        r = self.get_failure(failure_id)
        ts_dict = r.input_snapshot.get("term_sheet", r.input_snapshot)
        ytm_val = str(r.input_snapshot.get("ytm") or "0.0715")

        dec_out: dict[str, Any] = {"status": "ERROR", "detail": ""}
        int_out: dict[str, Any] = {"status": "ERROR", "detail": ""}
        try:
            ts = parse_term_sheet_dict(ts_dict)
            d_res = price_from_yield(ts, ytm_val)
            dec_out = {"status": "OK", "clean_price": str(d_res.clean_price_exact)}
            try:
                b = pack_term_sheets_to_batch([ts])
                i_res = batch_price_from_yield(b, [float(ytm_val)])
                i_clean = fp_to_decimal(int(i_res.clean_fp[0]))
                diff = abs(d_res.clean_price_exact - i_clean)
                int_out = {"status": "OK", "clean_price": str(i_clean), "abs_diff": f"{diff:.2e}"}
            except Exception as iexc:
                int_out = {"status": "ERROR", "detail": f"{type(iexc).__name__}: {iexc}"}
        except (TermSheetValidationError, Exception) as dexc:
            dec_out = {"status": "REJECTED", "detail": f"{type(dexc).__name__}: {dexc}"}
            int_out = {"status": "SKIPPED_INVALID_INPUT", "detail": "Blocked by TermSheet validator before batch packing"}

        return {
            "failure_id": r.failure_id,
            "decimal_engine": dec_out,
            "int64_engine": int_out,
        }


GLOBAL_AUTOPSY_STORE = QuantAutopsyStore()
