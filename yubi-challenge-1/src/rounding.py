"""Deterministic Decimal arithmetic contexts and boundary rounding policies.

Hard rule: monetary values, rates, and day-count fractions NEVER use binary
floating-point (`float`) in the reference engine. All intermediate sums and
solver iterations retain 28 digits of Decimal precision; rounding is applied
strictly at defined output/settlement boundaries.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import (
    Context,
    Decimal,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    localcontext,
)
from enum import Enum
from typing import Union

DecimalLike = Union[Decimal, int, str]

WORKING_PRECISION = 28
ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TEN_THOUSAND = Decimal("10000")


class RoundingProfileName(str, Enum):
    INDIA_FIMMDA = "INDIA_FIMMDA"
    ICMA_EUROBOND = "ICMA_EUROBOND"
    US_TREASURY = "US_TREASURY"
    EXACT = "EXACT"


@dataclass(frozen=True)
class RoundingProfile:
    """Defines rounding mode and decimal places at reporting boundaries."""

    name: RoundingProfileName
    rounding_mode: str
    quote_dp: int | None       # Clean / Dirty price per 100 face value
    accrued_dp: int | None     # Accrued interest per 100 face value
    cash_dp: int | None        # Settlement consideration in currency units (e.g. paise/cents)
    rate_dp: int | None        # Decimal rate / yield (e.g. 6 d.p. = 0.0001% = 0.01 bps)
    round_cashflows: bool      # Whether individual scheduled cash flows are rounded to cash_dp


ROUNDING_PROFILES: dict[RoundingProfileName, RoundingProfile] = {
    RoundingProfileName.INDIA_FIMMDA: RoundingProfile(
        name=RoundingProfileName.INDIA_FIMMDA,
        rounding_mode=ROUND_HALF_UP,
        quote_dp=4,
        accrued_dp=4,
        cash_dp=2,
        rate_dp=6,
        round_cashflows=False,
    ),
    RoundingProfileName.ICMA_EUROBOND: RoundingProfile(
        name=RoundingProfileName.ICMA_EUROBOND,
        rounding_mode=ROUND_HALF_EVEN,
        quote_dp=4,
        accrued_dp=4,
        cash_dp=2,
        rate_dp=6,
        round_cashflows=False,
    ),
    RoundingProfileName.US_TREASURY: RoundingProfile(
        name=RoundingProfileName.US_TREASURY,
        rounding_mode=ROUND_HALF_UP,
        quote_dp=6,
        accrued_dp=6,
        cash_dp=2,
        rate_dp=6,
        round_cashflows=False,
    ),
    RoundingProfileName.EXACT: RoundingProfile(
        name=RoundingProfileName.EXACT,
        rounding_mode=ROUND_HALF_UP,
        quote_dp=None,
        accrued_dp=None,
        cash_dp=None,
        rate_dp=None,
        round_cashflows=False,
    ),
}


def get_rounding_profile(name: RoundingProfileName | str) -> RoundingProfile:
    """Resolve a rounding profile by enum or string name."""
    if isinstance(name, RoundingProfileName):
        return ROUNDING_PROFILES[name]
    try:
        key = RoundingProfileName(name)
    except ValueError as exc:
        valid = ", ".join(p.value for p in RoundingProfileName)
        raise ValueError(f"Unknown rounding profile '{name}'. Valid options: {valid}") from exc
    return ROUNDING_PROFILES[key]


def working_context(rounding_mode: str = ROUND_HALF_UP) -> Context:
    """Return an isolated Decimal Context with 28-digit working precision."""
    return Context(prec=WORKING_PRECISION, rounding=rounding_mode)


def with_working_context(rounding_mode: str = ROUND_HALF_UP):
    """Context manager setting deterministic 28-digit Decimal precision."""
    return localcontext(working_context(rounding_mode))


def to_decimal(value: DecimalLike, field_name: str = "value") -> Decimal:
    """Convert int, str, or Decimal to Decimal. Explicitly rejects float."""
    if isinstance(value, bool):
        raise TypeError(f"{field_name} cannot be a bool; expected Decimal, int, or str")
    if isinstance(value, float):
        raise TypeError(
            f"Float rejected for '{field_name}' ({value!r}): binary floats are "
            "forbidden for monetary values and rates. Pass str, int, or Decimal."
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{field_name} must be finite, got {value}")
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{field_name} cannot be an empty string")
        try:
            d = Decimal(stripped)
        except Exception as exc:
            raise ValueError(f"Invalid Decimal string for '{field_name}': {value!r}") from exc
        if not d.is_finite():
            raise ValueError(f"{field_name} must be finite, got {value}")
        return d
    raise TypeError(
        f"Unsupported type {type(value).__name__} for '{field_name}'; "
        "expected Decimal, int, or str"
    )


def quantize_dp(value: Decimal, dp: int | None, mode: str = ROUND_HALF_UP) -> Decimal:
    """Quantize a Decimal to `dp` decimal places using `mode`. No-op if dp is None."""
    if dp is None:
        return value
    if dp < 0:
        raise ValueError(f"Decimal places must be non-negative, got {dp}")
    exponent = Decimal(10) ** (-dp)
    return value.quantize(exponent, rounding=mode)


def reconcile_clean_dirty(
    dirty_exact: Decimal,
    accrued_exact: Decimal,
    profile: RoundingProfile,
) -> tuple[Decimal, Decimal, Decimal]:
    """Round (clean, accrued, dirty) at the output boundary while preserving clean + accrued == dirty.

    Rounding all three independently can produce a 1-ULP discrepancy. We round
    `dirty` and `accrued` to their profile precision and derive `clean = dirty - accrued`
    (when quote_dp == accrued_dp, clean is automatically quantized to quote_dp).
    """
    accrued_out = quantize_dp(accrued_exact, profile.accrued_dp, profile.rounding_mode)
    dirty_out = quantize_dp(dirty_exact, profile.quote_dp, profile.rounding_mode)
    clean_out = quantize_dp(dirty_out - accrued_out, profile.quote_dp, profile.rounding_mode)
    # Re-align dirty_out if quote_dp != accrued_dp
    dirty_out = clean_out + accrued_out
    return clean_out, accrued_out, dirty_out
