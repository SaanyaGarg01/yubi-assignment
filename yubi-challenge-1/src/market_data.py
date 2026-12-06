"""Market data management module with provenance, validation, freshness checks,
CSV/JSON import, and clearly labelled demonstration curve snapshots.

Note: No external live market feed is integrated; built-in datasets are explicitly
tagged `is_demo_data=True`.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
import threading
from typing import Any

from curve import CurveInstrument
from rounding import ZERO, to_decimal

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@dataclass
class MarketDataRecord:
    """Versioned, validated market curve or spread dataset."""

    dataset_id: str
    name: str
    curve_type: str               # "sovereign", "ois_swap", "custom"
    reference_date: date
    source: str
    timestamp_utc: str
    is_demo_data: bool
    validation_status: str        # "VALIDATED", "WARNINGS", "INVALID"
    instruments: list[dict[str, Any]]
    issues: list[str] = field(default_factory=list)


def validate_curve_instruments(
    raw_instruments: list[dict[str, Any]],
    *,
    reference_date: date,
    max_age_days: int = 3650,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Detect missing fields, duplicates, out-of-range rates, and staleness."""
    issues: list[str] = []
    cleaned: list[dict[str, Any]] = []
    seen_tenors: set[Decimal] = set()

    if not raw_instruments:
        return "INVALID", ["Dataset contains zero instruments"], []

    for idx, row in enumerate(raw_instruments):
        if "tenor_years" not in row or row["tenor_years"] in (None, ""):
            issues.append(f"Row {idx + 1}: missing tenor_years")
            continue
        if "rate" not in row or row["rate"] in (None, ""):
            issues.append(f"Row {idx + 1}: missing rate")
            continue
        try:
            tenor = to_decimal(row["tenor_years"], f"row[{idx}].tenor_years")
            rate = to_decimal(row["rate"], f"row[{idx}].rate")
        except (TypeError, ValueError) as exc:
            issues.append(f"Row {idx + 1}: {exc}")
            continue

        if tenor <= ZERO or tenor > Decimal("100"):
            issues.append(f"Row {idx + 1}: tenor_years {tenor} out of (0, 100]")
            continue
        if rate < Decimal("-0.10") or rate > Decimal("1.0"):
            issues.append(f"Row {idx + 1}: rate {rate} outside [-10%, 100%]")
            continue
        if tenor in seen_tenors:
            issues.append(f"Row {idx + 1}: duplicate tenor {tenor}Y")
            continue
        seen_tenors.add(tenor)

        inst_type = str(row.get("instrument_type") or "par_bond").strip().lower()
        if inst_type not in ("deposit", "zero", "par_bond"):
            issues.append(f"Row {idx + 1}: unknown instrument_type '{inst_type}'")
            continue

        cleaned.append({
            "tenor_years": str(tenor),
            "rate": str(rate),
            "instrument_type": inst_type,
            "frequency": int(row.get("frequency") or 2),
        })

    cleaned.sort(key=lambda r: Decimal(r["tenor_years"]))
    age_days = (date.today() - reference_date).days
    if age_days > max_age_days:
        issues.append(f"Stale reference_date {reference_date} ({age_days} days old)")

    if not cleaned:
        status = "INVALID"
    elif issues:
        status = "WARNINGS"
    else:
        status = "VALIDATED"
    return status, issues, cleaned


class MarketDataStore:
    """Thread-safe store managing reference curves, historical demo snapshots, and imports."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._datasets: dict[str, MarketDataRecord] = {}
        self._load_defaults()

    def _load_defaults(self) -> None:
        gsec_path = _DATA_DIR / "india_sovereign_curve.json"
        base_insts: list[dict[str, Any]] = []
        ref_dt = date(2025, 2, 11)
        if gsec_path.exists():
            raw = json.loads(gsec_path.read_text(encoding="utf-8"))
            ref_dt = date.fromisoformat(raw["reference_date"])
            base_insts = raw["instruments"]

        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

        status, issues, cleaned = validate_curve_instruments(base_insts, reference_date=ref_dt)
        self._datasets["in_gsec_current"] = MarketDataRecord(
            dataset_id="in_gsec_current",
            name="India Sovereign G-Sec Curve (Demo T-0)",
            curve_type="sovereign",
            reference_date=ref_dt,
            source="Demo Dataset (data/india_sovereign_curve.json)",
            timestamp_utc=now_iso,
            is_demo_data=True,
            validation_status=status,
            instruments=cleaned,
            issues=issues,
        )

        ois_insts = [
            {
                "tenor_years": r["tenor_years"],
                "rate": f"{(Decimal(r['rate']) - Decimal('0.0022')):.4f}",
                "instrument_type": r["instrument_type"],
                "frequency": r.get("frequency", 2),
            }
            for r in cleaned
        ]
        st_ois, iss_ois, cl_ois = validate_curve_instruments(ois_insts, reference_date=ref_dt)
        self._datasets["in_mibor_ois"] = MarketDataRecord(
            dataset_id="in_mibor_ois",
            name="India MIBOR OIS Swap Curve (Demo)",
            curve_type="ois_swap",
            reference_date=ref_dt,
            source="Demo Dataset (Simulated OIS Curve)",
            timestamp_utc=now_iso,
            is_demo_data=True,
            validation_status=st_ois,
            instruments=cl_ois,
            issues=iss_ois,
        )

        hist_insts = [
            {
                "tenor_years": r["tenor_years"],
                "rate": f"{(Decimal(r['rate']) + Decimal('0.0015') + Decimal('0.0001') * min(Decimal(r['tenor_years']), Decimal('15'))):.4f}",
                "instrument_type": r["instrument_type"],
                "frequency": r.get("frequency", 2),
            }
            for r in cleaned
        ]
        hist_dt = date(2025, 1, 13)
        st_h, iss_h, cl_h = validate_curve_instruments(hist_insts, reference_date=hist_dt)
        self._datasets["in_gsec_t30d"] = MarketDataRecord(
            dataset_id="in_gsec_t30d",
            name="India Sovereign G-Sec Snapshot (Demo T-30d)",
            curve_type="sovereign",
            reference_date=hist_dt,
            source="Demo Historical Snapshot (T-30d)",
            timestamp_utc=now_iso,
            is_demo_data=True,
            validation_status=st_h,
            instruments=cl_h,
            issues=iss_h,
        )

    def list_datasets(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "dataset_id": ds.dataset_id,
                    "name": ds.name,
                    "curve_type": ds.curve_type,
                    "reference_date": str(ds.reference_date),
                    "source": ds.source,
                    "timestamp_utc": ds.timestamp_utc,
                    "is_demo_data": ds.is_demo_data,
                    "validation_status": ds.validation_status,
                    "instrument_count": len(ds.instruments),
                    "issues": ds.issues,
                    "instruments": ds.instruments,
                }
                for ds in self._datasets.values()
            ]

    def get_dataset(self, dataset_id: str) -> MarketDataRecord:
        with self._lock:
            if dataset_id not in self._datasets:
                raise KeyError(f"Unknown market dataset '{dataset_id}'")
            return self._datasets[dataset_id]

    def import_csv_or_json(
        self,
        *,
        dataset_id: str,
        name: str,
        curve_type: str,
        reference_date: date,
        source: str,
        raw_text: str,
        fmt: str,
    ) -> MarketDataRecord:
        """Import and validate custom market curve instruments from CSV or JSON."""
        fmt_l = fmt.lower().strip()
        if fmt_l == "json":
            parsed = json.loads(raw_text, parse_float=Decimal)
            raw_insts = parsed["instruments"] if isinstance(parsed, dict) and "instruments" in parsed else parsed
            if not isinstance(raw_insts, list):
                raise ValueError("JSON curve payload must be a list or object with 'instruments'")
        elif fmt_l == "csv":
            reader = csv.DictReader(io.StringIO(raw_text.strip()))
            raw_insts = [dict(r) for r in reader]
        else:
            raise ValueError(f"Unsupported format '{fmt}'; expected 'csv' or 'json'")

        status, issues, cleaned = validate_curve_instruments(raw_insts, reference_date=reference_date)
        if status == "INVALID":
            raise ValueError(f"Market data import failed validation: {'; '.join(issues)}")

        rec = MarketDataRecord(
            dataset_id=dataset_id,
            name=name,
            curve_type=curve_type,
            reference_date=reference_date,
            source=source,
            timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            is_demo_data=False,
            validation_status=status,
            instruments=cleaned,
            issues=issues,
        )
        with self._lock:
            self._datasets[dataset_id] = rec
        return rec

    @staticmethod
    def to_curve_instruments(record: MarketDataRecord) -> list[CurveInstrument]:
        return [
            CurveInstrument(
                tenor_years=Decimal(str(i["tenor_years"])),
                rate=Decimal(str(i["rate"])),
                instrument_type=i["instrument_type"],
                frequency=int(i["frequency"]),
            )
            for i in record.instruments
        ]


GLOBAL_MARKET_DATA = MarketDataStore()
