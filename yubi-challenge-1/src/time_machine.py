"""VALUATION TIME MACHINE: Historical valuation persistence, diffing, timeline & replay.

Tracks input_hash, output_hash, term_sheet, market_data_snapshot, curve_version,
engine_version, rounding_profile, and outputs. Clearly distinguishes between
exact original-engine reproduction vs recalculating historical inputs under the
current engine version.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import threading
from typing import Any

from curve import CurveInstrument, CurveInterpolation, bootstrap_zero_curve
from pricing import price_from_yield
from reporting import ENGINE_VERSION
from risk import compute_risk_metrics
from rounding import HUNDRED
from schema import parse_term_sheet_dict


@dataclass(frozen=True)
class TimeMachineSnapshot:
    snapshot_id: str
    instrument_id: str
    term_sheet: dict[str, Any]
    ytm: str
    settlement_date: str
    market_data_snapshot: dict[str, Any] | None
    curve_version: str
    engine_version: str
    rounding_profile: str
    timestamp_utc: str
    outputs: dict[str, Any]
    input_hash: str
    output_hash: str


class ValuationTimeMachine:
    """Thread-safe historical valuation store supporting diffing & controlled replay."""

    def __init__(self, maxlen: int = 100) -> None:
        self._lock = threading.Lock()
        self._snapshots: deque[TimeMachineSnapshot] = deque(maxlen=maxlen)
        self._seq = 0
        self._seed_demo_timeline()

    def _seed_demo_timeline(self) -> None:
        """Seed 3 realistic reproducible historical valuation points for 7.18% GS 2033."""
        base_ts = {
            "instrument_id": "IN0020230085",
            "issuer_type": "sovereign",
            "currency": "INR",
            "face_value": "1000.00",
            "issue_date": "2023-08-14",
            "maturity_date": "2033-08-14",
            "settlement": {"settlement_date": "2025-01-13"},
            "coupon": {"type": "fixed", "rate": "0.0718", "frequency": "semi_annual", "day_count": "30E/360_ISDA"},
            "schedule_conventions": {"calendar": "IN_MUMBAI", "business_day_convention": "modified_following", "accrual_convention": "unadjusted"},
            "pricing_conventions": {"yield_compounding": "periodic", "rounding_profile": "INDIA_FIMMDA"},
        }
        demos = [
            ("2025-01-13", "0.0732", "in_gsec_t30d", "0.2.0", "2025-01-13T10:30:00+00:00"),
            ("2025-02-04", "0.0721", "in_gsec_t7d", "0.3.0", "2025-02-04T10:30:00+00:00"),
            ("2025-02-11", "0.0715", "in_gsec_current", ENGINE_VERSION, "2025-02-11T10:30:00+00:00"),
        ]
        for settle_str, y_str, curve_ver, eng_ver, ts_utc in demos:
            ts_dict = {**base_ts, "settlement": {"settlement_date": settle_str}}
            ts = parse_term_sheet_dict(ts_dict)
            res = price_from_yield(ts, y_str)
            risk = compute_risk_metrics(ts, ytm=y_str)
            outputs = {
                "clean_price": str(res.clean_price_rounded),
                "dirty_price": str(res.dirty_price_rounded),
                "accrued_interest": str(res.accrued_rounded),
                "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
                "mod_duration": f"{risk.modified_duration:.4f}",
                "dv01_per_100": f"{risk.dv01_per_100:.6f}",
            }
            self.record_snapshot(
                term_sheet=ts_dict,
                ytm=str(res.ytm_exact),
                settlement_date=settle_str,
                market_data_snapshot={"curve_id": curve_ver, "is_demo_data": True},
                curve_version=curve_ver,
                engine_version=eng_ver,
                rounding_profile=res.rounding_profile,
                outputs=outputs,
                timestamp_utc=ts_utc,
            )

    def record_snapshot(
        self,
        *,
        term_sheet: dict[str, Any],
        ytm: str,
        settlement_date: str,
        market_data_snapshot: dict[str, Any] | None,
        curve_version: str,
        engine_version: str,
        rounding_profile: str,
        outputs: dict[str, Any],
        timestamp_utc: str | None = None,
    ) -> TimeMachineSnapshot:
        in_payload = {
            "term_sheet": term_sheet,
            "ytm": ytm,
            "settlement_date": settlement_date,
            "curve_version": curve_version,
            "rounding_profile": rounding_profile,
        }
        in_hash = hashlib.sha256(json.dumps(in_payload, sort_keys=True, default=str).encode()).hexdigest()[:16]
        out_hash = hashlib.sha256(json.dumps(outputs, sort_keys=True, default=str).encode()).hexdigest()[:16]

        with self._lock:
            self._seq += 1
            snap = TimeMachineSnapshot(
                snapshot_id=f"TM-{self._seq:04d}",
                instrument_id=str(term_sheet.get("instrument_id", "UNKNOWN")),
                term_sheet=term_sheet,
                ytm=ytm,
                settlement_date=settlement_date,
                market_data_snapshot=market_data_snapshot,
                curve_version=curve_version,
                engine_version=engine_version,
                rounding_profile=rounding_profile,
                timestamp_utc=timestamp_utc or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                outputs=outputs,
                input_hash=in_hash,
                output_hash=out_hash,
            )
            self._snapshots.appendleft(snap)
            return snap

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "snapshot_id": s.snapshot_id,
                    "instrument_id": s.instrument_id,
                    "settlement_date": s.settlement_date,
                    "ytm": s.ytm,
                    "curve_version": s.curve_version,
                    "engine_version": s.engine_version,
                    "rounding_profile": s.rounding_profile,
                    "timestamp_utc": s.timestamp_utc,
                    "outputs": s.outputs,
                    "input_hash": s.input_hash,
                    "output_hash": s.output_hash,
                    "original_engine_available": s.engine_version == ENGINE_VERSION,
                }
                for s in self._snapshots
            ]

    def get_snapshot(self, snapshot_id: str) -> TimeMachineSnapshot:
        with self._lock:
            for s in self._snapshots:
                if s.snapshot_id == snapshot_id:
                    return s
        raise KeyError(f"Snapshot '{snapshot_id}' not found")

    def compare_snapshots(self, id_a: str, id_b: str) -> dict[str, Any]:
        a = self.get_snapshot(id_a)
        b = self.get_snapshot(id_b)

        input_diffs: list[dict[str, str]] = []
        checks = [
            ("instrument_id", a.instrument_id, b.instrument_id),
            ("settlement_date", a.settlement_date, b.settlement_date),
            ("ytm", a.ytm, b.ytm),
            ("curve_version", a.curve_version, b.curve_version),
            ("engine_version", a.engine_version, b.engine_version),
            ("rounding_profile", a.rounding_profile, b.rounding_profile),
            ("coupon.rate", str(a.term_sheet.get("coupon", {}).get("rate")), str(b.term_sheet.get("coupon", {}).get("rate"))),
            ("coupon.day_count", str(a.term_sheet.get("coupon", {}).get("day_count")), str(b.term_sheet.get("coupon", {}).get("day_count"))),
        ]
        for field_name, va, vb in checks:
            if va != vb:
                input_diffs.append({"parameter": field_name, "snapshot_a": va, "snapshot_b": vb})

        output_deltas: dict[str, str] = {}
        for k in ("clean_price", "dirty_price", "accrued_interest", "ytm_pct", "mod_duration"):
            if k in a.outputs and k in b.outputs:
                delta = Decimal(str(b.outputs[k])) - Decimal(str(a.outputs[k]))
                output_deltas[k] = f"{delta:+.4f}"

        return {
            "snapshot_a": {"id": a.snapshot_id, "timestamp": a.timestamp_utc, "outputs": a.outputs, "input_hash": a.input_hash},
            "snapshot_b": {"id": b.snapshot_id, "timestamp": b.timestamp_utc, "outputs": b.outputs, "input_hash": b.input_hash},
            "input_changes": input_diffs,
            "output_deltas": output_deltas,
        }

    def replay_snapshot(self, snapshot_id: str, *, mode: str = "current") -> dict[str, Any]:
        """Replay a snapshot under `current` engine or verify availability of `original` engine."""
        s = self.get_snapshot(snapshot_id)
        if mode == "original" and s.engine_version != ENGINE_VERSION:
            return {
                "snapshot_id": s.snapshot_id,
                "mode": "original",
                "reproduced_exact": False,
                "original_engine_version": s.engine_version,
                "current_engine_version": ENGINE_VERSION,
                "message": (
                    f"Exact historical engine v{s.engine_version} binary is not loaded in this runtime "
                    f"(active: v{ENGINE_VERSION}). Switch mode to 'current' to recalculate these inputs "
                    "using the current deterministic engine."
                ),
            }

        ts = parse_term_sheet_dict(s.term_sheet)
        res = price_from_yield(ts, s.ytm)
        risk = compute_risk_metrics(ts, ytm=s.ytm)
        recalc_outputs = {
            "clean_price": str(res.clean_price_rounded),
            "dirty_price": str(res.dirty_price_rounded),
            "accrued_interest": str(res.accrued_rounded),
            "ytm_pct": f"{(res.ytm_exact * HUNDRED):.4f}",
            "mod_duration": f"{risk.modified_duration:.4f}",
            "dv01_per_100": f"{risk.dv01_per_100:.6f}",
        }
        out_hash = hashlib.sha256(json.dumps(recalc_outputs, sort_keys=True, default=str).encode()).hexdigest()[:16]
        return {
            "snapshot_id": s.snapshot_id,
            "mode": mode,
            "reproduced_exact": out_hash == s.output_hash,
            "original_engine_version": s.engine_version,
            "current_engine_version": ENGINE_VERSION,
            "original_output_hash": s.output_hash,
            "recalculated_output_hash": out_hash,
            "original_outputs": s.outputs,
            "recalculated_outputs": recalc_outputs,
            "message": "Exact SHA-256 bit-identical reproduction verified." if out_hash == s.output_hash else "Recalculated under current engine with output differences.",
        }


GLOBAL_TIME_MACHINE = ValuationTimeMachine()
