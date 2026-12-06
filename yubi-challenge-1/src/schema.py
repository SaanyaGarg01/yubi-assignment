"""Declarative Term-Sheet DSL schema with strict Decimal parsing and validation.

Every instrument (G-Sec, corporate NCD, floating-rate bond, step-up/down,
amortising PTC, callable/putable) is defined purely as JSON/YAML configuration.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from calendars import BusinessDayConvention, KNOWN_CALENDARS
from daycount import DayCountConvention
from rounding import HUNDRED, RoundingProfileName, ZERO, to_decimal


def _parse_decimal(v: Any) -> Decimal:
    return to_decimal(v, "numeric_field")


StrictDecimal = Annotated[Decimal, BeforeValidator(_parse_decimal)]


class CouponType(str, Enum):
    FIXED = "fixed"
    ZERO = "zero"
    TBILL = "tbill"
    PERPETUAL = "perpetual"
    FLOATING = "floating"
    STEP_UP = "step_up"
    STEP_DOWN = "step_down"


class Frequency(str, Enum):
    ANNUAL = "annual"
    SEMI_ANNUAL = "semi_annual"
    QUARTERLY = "quarterly"
    MONTHLY = "monthly"
    NONE = "none"

    @property
    def periods_per_year(self) -> int:
        return {
            Frequency.ANNUAL: 1,
            Frequency.SEMI_ANNUAL: 2,
            Frequency.QUARTERLY: 4,
            Frequency.MONTHLY: 12,
            Frequency.NONE: 0,
        }[self]

    @property
    def months_per_period(self) -> int:
        return {
            Frequency.ANNUAL: 12,
            Frequency.SEMI_ANNUAL: 6,
            Frequency.QUARTERLY: 3,
            Frequency.MONTHLY: 1,
            Frequency.NONE: 0,
        }[self]


class AccrualConvention(str, Enum):
    UNADJUSTED = "unadjusted"
    ADJUSTED = "adjusted"


class GenerationRule(str, Enum):
    BACKWARD = "backward"
    FORWARD = "forward"


class StubType(str, Enum):
    NONE = "none"
    SHORT_FIRST = "short_first"
    LONG_FIRST = "long_first"
    SHORT_LAST = "short_last"
    LONG_LAST = "long_last"


class RedemptionType(str, Enum):
    BULLET = "bullet"
    AMORTISING = "amortising"


class YieldCompounding(str, Enum):
    PERIODIC = "periodic"
    ANNUAL = "annual"
    CONTINUOUS = "continuous"


class StepRateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_date: date
    rate: StrictDecimal

    @model_validator(mode="after")
    def _check_rate(self) -> StepRateSpec:
        if self.rate < ZERO:
            raise ValueError(f"step rate cannot be negative, got {self.rate}")
        return self


class FloatingRateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index_name: str = Field(..., min_length=1)
    spread_bps: StrictDecimal = ZERO
    floor_rate: StrictDecimal | None = None
    cap_rate: StrictDecimal | None = None
    fixing_lag_days: int = Field(default=2, ge=0, le=30)
    fixing_calendar: str | None = None
    current_fixing: StrictDecimal | None = None
    forward_fixings: dict[date, StrictDecimal] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_bounds(self) -> FloatingRateSpec:
        if (
            self.floor_rate is not None
            and self.cap_rate is not None
            and self.floor_rate > self.cap_rate
        ):
            raise ValueError(
                f"floating.floor_rate ({self.floor_rate}) cannot exceed "
                f"floating.cap_rate ({self.cap_rate})"
            )
        if self.fixing_calendar is not None and self.fixing_calendar.upper() not in KNOWN_CALENDARS:
            valid = ", ".join(sorted(KNOWN_CALENDARS))
            raise ValueError(
                f"Unknown floating.fixing_calendar '{self.fixing_calendar}'. Valid: {valid}"
            )
        return self


class CouponSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: CouponType = CouponType.FIXED
    rate: StrictDecimal = ZERO
    frequency: Frequency = Frequency.SEMI_ANNUAL
    day_count: DayCountConvention = DayCountConvention.THIRTY_E_360_ISDA
    step_schedule: list[StepRateSpec] = Field(default_factory=list)
    floating: FloatingRateSpec | None = None

    @model_validator(mode="after")
    def _validate_coupon(self) -> CouponSpec:
        if self.type in (CouponType.ZERO, CouponType.TBILL):
            label = "Zero-coupon bond" if self.type == CouponType.ZERO else "T-Bill instrument"
            if self.rate != ZERO:
                raise ValueError(f"{label} must have coupon.rate == 0")
            if self.frequency != Frequency.NONE:
                raise ValueError(f"{label} must have coupon.frequency == 'none'")
        else:
            if self.frequency == Frequency.NONE:
                raise ValueError(f"Coupon type '{self.type.value}' requires a periodic frequency")
            if self.type == CouponType.PERPETUAL and self.rate <= ZERO:
                raise ValueError("Perpetual bond requires positive coupon.rate")

        if self.type in (CouponType.STEP_UP, CouponType.STEP_DOWN):
            if not self.step_schedule:
                raise ValueError(f"Coupon type '{self.type.value}' requires non-empty step_schedule")
            for idx in range(1, len(self.step_schedule)):
                if self.step_schedule[idx].effective_date <= self.step_schedule[idx - 1].effective_date:
                    raise ValueError(
                        f"coupon.step_schedule[{idx}].effective_date must be strictly after previous entry"
                    )
                if (
                    self.type == CouponType.STEP_UP
                    and self.step_schedule[idx].rate < self.step_schedule[idx - 1].rate
                ):
                    raise ValueError("step_up schedule rates must be non-decreasing")
                if (
                    self.type == CouponType.STEP_DOWN
                    and self.step_schedule[idx].rate > self.step_schedule[idx - 1].rate
                ):
                    raise ValueError("step_down schedule rates must be non-increasing")

        if self.type == CouponType.FLOATING and self.floating is None:
            raise ValueError("Coupon type 'floating' requires a 'floating' specification")

        return self


class SettlementSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade_date: date | None = None
    settlement_days: int = Field(default=1, ge=0, le=10)
    settlement_date: date | None = None

    @model_validator(mode="after")
    def _validate_settlement(self) -> SettlementSpec:
        if self.trade_date is None and self.settlement_date is None:
            raise ValueError("Provide either settlement.settlement_date or settlement.trade_date")
        if (
            self.trade_date is not None
            and self.settlement_date is not None
            and self.settlement_date < self.trade_date
        ):
            raise ValueError("settlement.settlement_date cannot precede settlement.trade_date")
        return self


class ScheduleConventions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendar: str = "IN_MUMBAI"
    custom_holidays: list[date] = Field(default_factory=list)
    business_day_convention: BusinessDayConvention = BusinessDayConvention.MODIFIED_FOLLOWING
    accrual_convention: AccrualConvention = AccrualConvention.UNADJUSTED
    generation_rule: GenerationRule = GenerationRule.BACKWARD
    end_of_month: bool = True
    first_coupon_date: date | None = None
    penultimate_coupon_date: date | None = None
    stub_type: StubType = StubType.NONE
    ex_coupon_days: int = Field(default=0, ge=0, le=60)
    ex_coupon_business_days: bool = False
    record_date_days: int = Field(default=0, ge=0, le=60)

    @model_validator(mode="after")
    def _validate_calendar(self) -> ScheduleConventions:
        if self.calendar.upper() not in KNOWN_CALENDARS:
            valid = ", ".join(sorted(KNOWN_CALENDARS))
            raise ValueError(f"Unknown calendar '{self.calendar}'. Valid options: {valid}")
        return self


class AmortisationEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    principal_pct: StrictDecimal

    @model_validator(mode="after")
    def _validate_pct(self) -> AmortisationEvent:
        if self.principal_pct <= ZERO or self.principal_pct > HUNDRED:
            raise ValueError(
                f"amortisation principal_pct must be in (0, 100], got {self.principal_pct}"
            )
        return self


class RedemptionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: RedemptionType = RedemptionType.BULLET
    redemption_price_pct: StrictDecimal = HUNDRED
    amortisation_schedule: list[AmortisationEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_redemption(self) -> RedemptionSpec:
        if self.redemption_price_pct <= ZERO:
            raise ValueError("redemption.redemption_price_pct must be positive")
        if self.type == RedemptionType.AMORTISING:
            if not self.amortisation_schedule:
                raise ValueError("Amortising bond requires non-empty amortisation_schedule")
            total = sum((e.principal_pct for e in self.amortisation_schedule), ZERO)
            if total != HUNDRED:
                raise ValueError(
                    f"amortisation_schedule principal_pct entries must sum to 100, got {total}"
                )
            for idx in range(1, len(self.amortisation_schedule)):
                if self.amortisation_schedule[idx].date <= self.amortisation_schedule[idx - 1].date:
                    raise ValueError("amortisation_schedule dates must be strictly increasing")
        return self


class OptionExerciseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    price_pct: StrictDecimal = HUNDRED
    notice_days: int = Field(default=15, ge=0, le=180)

    @model_validator(mode="after")
    def _validate_price(self) -> OptionExerciseSpec:
        if self.price_pct <= ZERO:
            raise ValueError(f"Option exercise price_pct must be positive, got {self.price_pct}")
        return self


class EmbeddedOptionsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_schedule: list[OptionExerciseSpec] = Field(default_factory=list)
    put_schedule: list[OptionExerciseSpec] = Field(default_factory=list)


class PricingConventions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    yield_compounding: YieldCompounding = YieldCompounding.PERIODIC
    rounding_profile: RoundingProfileName = RoundingProfileName.INDIA_FIMMDA


class TermSheet(BaseModel):
    """Canonical declarative term sheet for any fixed-income instrument."""

    model_config = ConfigDict(extra="forbid")

    instrument_id: str = Field(..., min_length=1)
    issuer_type: str = "corporate"
    sector: str = "General"
    credit_rating: str = "AAA"
    currency: str = Field(default="INR", min_length=3, max_length=3)
    face_value: StrictDecimal = Decimal("1000")
    issue_date: date
    maturity_date: date | None = None
    settlement: SettlementSpec
    coupon: CouponSpec = Field(default_factory=CouponSpec)
    schedule_conventions: ScheduleConventions = Field(default_factory=ScheduleConventions)
    redemption: RedemptionSpec = Field(default_factory=RedemptionSpec)
    embedded_options: EmbeddedOptionsSpec = Field(default_factory=EmbeddedOptionsSpec)
    pricing_conventions: PricingConventions = Field(default_factory=PricingConventions)

    @model_validator(mode="after")
    def _cross_validate(self) -> TermSheet:
        if self.face_value <= ZERO:
            raise ValueError(f"face_value must be positive, got {self.face_value}")

        if self.coupon.type == CouponType.PERPETUAL:
            if self.redemption.type != RedemptionType.BULLET:
                raise ValueError("Perpetual bond cannot have amortising redemption")
            if self.maturity_date is not None and self.maturity_date <= self.issue_date:
                raise ValueError("maturity_date must be after issue_date")
            return self

        if self.maturity_date is None:
            raise ValueError("maturity_date is required for non-perpetual instruments")
        if self.maturity_date <= self.issue_date:
            raise ValueError(
                f"maturity_date ({self.maturity_date}) must be after issue_date ({self.issue_date})"
            )

        sc = self.schedule_conventions
        if sc.first_coupon_date is not None:
            if not (self.issue_date < sc.first_coupon_date <= self.maturity_date):
                raise ValueError(
                    "schedule_conventions.first_coupon_date must lie in (issue_date, maturity_date]"
                )
        if sc.penultimate_coupon_date is not None:
            if not (self.issue_date <= sc.penultimate_coupon_date < self.maturity_date):
                raise ValueError(
                    "schedule_conventions.penultimate_coupon_date must lie in [issue_date, maturity_date)"
                )
        if (
            sc.first_coupon_date is not None
            and sc.penultimate_coupon_date is not None
            and sc.first_coupon_date > sc.penultimate_coupon_date
        ):
            raise ValueError("first_coupon_date cannot be after penultimate_coupon_date")

        if self.redemption.type == RedemptionType.AMORTISING:
            for ev in self.redemption.amortisation_schedule:
                if not (self.issue_date < ev.date <= self.maturity_date):
                    raise ValueError(
                        f"Amortisation event date {ev.date} must lie in (issue_date, maturity_date]"
                    )
            if self.redemption.amortisation_schedule[-1].date != self.maturity_date:
                raise ValueError("Final amortisation event must occur on maturity_date")

        for opt in self.embedded_options.call_schedule + self.embedded_options.put_schedule:
            if not (self.issue_date < opt.date < self.maturity_date):
                raise ValueError(
                    f"Option exercise date {opt.date} must lie strictly in (issue_date, maturity_date)"
                )
        return self


class _DecimalYamlLoader(yaml.SafeLoader):
    """YAML SafeLoader that parses floating-point literals directly as Decimal."""


def _yaml_decimal_constructor(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> Decimal:
    return Decimal(loader.construct_scalar(node))


_DecimalYamlLoader.add_constructor("tag:yaml.org,2002:float", _yaml_decimal_constructor)


class TermSheetValidationError(ValueError):
    """Human-readable term-sheet validation error."""


def parse_term_sheet_dict(data: dict[str, Any]) -> TermSheet:
    """Validate a raw dict into a TermSheet with human-readable error formatting."""
    try:
        return TermSheet.model_validate(data)
    except Exception as exc:
        raise TermSheetValidationError(f"Invalid term sheet: {exc}") from exc


def load_term_sheet(path: str | Path) -> TermSheet:
    """Load and validate a JSON or YAML term-sheet file without float coercion."""
    p = Path(path)
    raw_text = p.read_text(encoding="utf-8")
    suffix = p.suffix.lower()
    if suffix == ".json":
        data = json.loads(raw_text, parse_float=Decimal)
    elif suffix in (".yaml", ".yml"):
        data = yaml.load(raw_text, Loader=_DecimalYamlLoader)
    else:
        raise ValueError(f"Unsupported term-sheet file extension '{p.suffix}'; expected .json or .yaml")
    if not isinstance(data, dict):
        raise TermSheetValidationError(f"Term-sheet root in {p.name} must be a JSON/YAML object")
    return parse_term_sheet_dict(data)
