"""Money helpers. All financial arithmetic uses Decimal rounded to cents - never floats."""
from __future__ import annotations

import re
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def q(x) -> Decimal:
    """Quantize anything numeric to cents (banker-safe half-up)."""
    if isinstance(x, Decimal):
        return x.quantize(CENT, rounding=ROUND_HALF_UP)
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


_STRIP = re.compile(r"[\s$€£,]|CAD|USD|EUR|GBP", re.I)


def parse_amount(raw) -> Decimal | None:
    """Parse '1,234.56', '(12.00)', '-5', '12.00-', '$7' -> Decimal. None if absent/invalid."""
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return q(raw)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return q(raw)
    s = str(raw).strip()
    if not s or s in {"-", "--", "N/A", "n/a"}:
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.endswith("-"):
        neg, s = True, s[:-1]
    if s.upper().endswith("DR"):
        s = s[:-2]
    s = _STRIP.sub("", s)
    if s.startswith("-"):
        neg, s = (not neg), s[1:]
    if s.startswith("+"):
        s = s[1:]
    if not s:
        return None
    try:
        val = q(Decimal(s))
    except (InvalidOperation, ValueError):
        return None
    return -val if neg else val


def allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split `total` across `weights` in whole cents (largest-remainder) so the parts sum exactly."""
    if not weights:
        return []
    total = q(total)
    sign = -1 if total < 0 else 1
    cents = int((abs(total) / CENT).to_integral_value())
    w = [abs(Decimal(x)) for x in weights]
    wsum = sum(w)
    if wsum == 0:
        w = [Decimal(1)] * len(weights)
        wsum = Decimal(len(weights))
    raw = [Decimal(cents) * wi / wsum for wi in w]
    floors = [int(r.to_integral_value(rounding=ROUND_FLOOR)) for r in raw]
    remainder = cents - sum(floors)
    order = sorted(range(len(w)), key=lambda i: (raw[i] - floors[i], w[i]), reverse=True)
    for i in order[:remainder]:
        floors[i] += 1
    return [q(Decimal(sign * c) * CENT) for c in floors]


def fmt(d: Decimal | None) -> str:
    return "—" if d is None else f"{d:,.2f}"
