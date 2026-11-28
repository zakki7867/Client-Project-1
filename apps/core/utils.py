from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import ipaddress
from django.db import transaction

THREE_PLACES = Decimal("0.001")


def money_round(value) -> Decimal:
    """Round monetary amounts to 3 decimal places (Kuwaiti Dinar fils)."""
    if value is None:
        return Decimal("0.000")
    return Decimal(str(value)).quantize(THREE_PLACES, rounding=ROUND_HALF_UP)


def kd_fils_parts(value) -> tuple[str, str]:
    """Split a KWD Decimal into whole Dinars string and 3-digit Fils string."""
    rounded = money_round(value)
    whole = int(rounded)
    fils = int((rounded - Decimal(whole)) * Decimal("1000"))
    return f"{whole:,}", f"{fils:03d}"


_ONES = [
    "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
    "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
    "Seventeen", "Eighteen", "Nineteen",
]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
_SCALES = [(1_000_000_000, "Billion"), (1_000_000, "Million"), (1_000, "Thousand")]


def _int_to_words(n: int) -> str:
    """Convert a non-negative integer (< 1 trillion) to English words with proper 'and' phrasing."""
    if n == 0:
        return "Zero"

    def _under_1000(x: int) -> str:
        parts = []
        hundreds, rem = divmod(x, 100)
        if hundreds:
            parts.append(f"{_ONES[hundreds]} Hundred")
            if rem:
                parts.append("and")
        if rem:
            if rem < 20:
                parts.append(_ONES[rem])
            else:
                tens, ones = divmod(rem, 10)
                parts.append(f"{_TENS[tens]}-{_ONES[ones]}" if ones else _TENS[tens])
        return " ".join(parts)

    segments = []
    remaining = n
    for scale_val, scale_name in _SCALES:
        chunk, remaining = divmod(remaining, scale_val)
        if chunk:
            segments.append(f"{_under_1000(chunk)} {scale_name}")
    if remaining:
        if segments and remaining < 100:
            segments.append(f"and {_under_1000(remaining)}")
        else:
            segments.append(_under_1000(remaining))
    return " ".join(segments)


def amount_in_words_kwd(value) -> str:
    """Format a KWD monetary amount into English words (Kuwaiti Dinars & Fils)."""
    rounded = abs(money_round(value))
    dinars = int(rounded)
    fils = int((rounded - Decimal(dinars)) * Decimal("1000"))

    dinar_label = "Kuwaiti Dinar" if dinars == 1 else "Kuwaiti Dinars"
    result = f"{_int_to_words(dinars)} {dinar_label}"
    if fils > 0:
        fil_label = "Fil" if fils == 1 else "Fils"
        result = f"{result} and {_int_to_words(fils)} {fil_label}"
    return f"{result} Only"


def get_financial_year(on_date: date | None = None, start_month: int = 4) -> str:
    """Return financial year string (e.g., '2026-27') for a given date."""
    target = on_date or date.today()
    if target.month >= start_month:
        start_year = target.year
    else:
        start_year = target.year - 1
    end_year_short = str(start_year + 1)[-2:]
    return f"{start_year}-{end_year_short}"


def _normalize_ip(raw_ip: str | None) -> str | None:
    """Validate and strip optional port suffixes so PostgreSQL inet columns never reject proxy headers."""
    if not raw_ip:
        return None
    candidate = raw_ip.strip()
    if not candidate:
        return None
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(request) -> str | None:
    """Extract and validate client IP address from Django request."""
    if not request:
        return None
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        for part in x_forwarded_for.split(","):
            parsed = _normalize_ip(part)
            if parsed:
                return parsed
    return _normalize_ip(request.META.get("REMOTE_ADDR"))


@transaction.atomic
def next_sequence_number(prefix: str, model_cls=None, width: int = 5) -> str:
    """Generate unique concurrency-safe sequential document numbers using select_for_update."""
    from .models import DocumentSequence

    _, created = DocumentSequence.objects.get_or_create(
        prefix=prefix,
        defaults={"last_number": 0},
    )
    seq = DocumentSequence.objects.select_for_update().get(prefix=prefix)
    if created and model_cls is not None:
        last_obj = model_cls.objects.order_by("-id").first()
        if last_obj is not None:
            seq.last_number = max(seq.last_number, last_obj.id)
    seq.last_number += 1
    seq.save(update_fields=["last_number"])
    return f"{prefix}-{seq.last_number:0{width}d}"
