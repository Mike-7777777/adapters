#!/usr/bin/env python3
"""Deterministic parity arithmetic and contract checks (ADP-PARITY / ADP-STATS).

Uses strict JSON decimal parsing (``parse_float=Decimal`` / bounded ``parse_int``)
and exact ``Fraction`` arithmetic to verify reported ``mean ± sample SEM`` strings
against raw ``*_runs`` / ``*_trials`` arrays without double-sqrt rounding drift
or floating-point overflow crashes. Pure stdlib, zero external dependencies.

Policy boundaries (automating ``docs/adapters.mdx`` with explicit implementation rules):
- Mean and sample SEM rounding checks use exact rational intervals for the
  *displayed* summary precision (including signed scientific-notation precision)
  under ``ROUND_HALF_UP`` and ``ROUND_HALF_EVEN``. We intentionally do NOT claim
  that an unsound heuristic bound "proves" rounded input arrays could have
  produced a discrepant summary; any mean discrepancy beyond displayed rounding
  emits ``ADP-STATS-MEAN-NEEDS-UNROUNDED`` (``info``, resolving to
  ``INSUFFICIENT_DATA`` unless a higher-priority ``FAIL``, ``NOT_APPLICABLE``,
  or ``NEEDS_REVIEW`` condition applies) when within a necessary input-rounding
  envelope, or ``FAIL`` otherwise.
- Range overlap is evaluated strictly (``max(A) >= min(B) and max(B) >= min(A)``)
  on the primary comparison pair using exact comparisons (and requires matching
  percent-vs-plain units across the pair). Non-overlap does not satisfy the
  matching criterion in ``docs/adapters.mdx``; this module surfaces it as a
  non-blocking structural ``warning`` (``ADP-PARITY-RANGE-OVERLAP``) and assigns
  ``NEEDS_REVIEW`` (when no deterministic ``ADP-STATS`` error also occurred) so
  semantic review can enforce the required investigation and overlap criterion.
  Near-boundary misses (``<= 1e-12``) still report ``ranges_overlap = False``
  with a separate ``near_boundary`` flag.
- Magnitudes and decimal exponents are bounded to ``±200`` (``MAX_ABS_EXPONENT``)
  to keep exact rational arithmetic bounded.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

NEAR_BOUNDARY_EPSILON = Decimal("1e-12")
NEAR_BOUNDARY_EPSILON_FRAC = Fraction(1, 10**12)
MAX_ABS_EXPONENT = 200
MAX_GFM_BACKTICK_FENCE = 80  # cmark-gfm MAXBACKTICKS limit (src/inlines.c)

SIDE_ORDER: tuple[str, ...] = (
    "original",
    "tb_adapter",
    "harbor",
    "original_json",
    "original_llm",
)

MetricStatus = Literal[
    "PASS", "FAIL", "NEEDS_REVIEW", "INSUFFICIENT_DATA", "NOT_APPLICABLE"
]

_NUM_PAT = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_NUM_EXACT_RE = re.compile(rf"^{_NUM_PAT}$")
_NUM_PREFIX_RE = re.compile(rf"^{_NUM_PAT}")
_BROKEN_PM_RE = re.compile(r"(?:±|\+/-)")
_EXACT_ORACLE_BETWEEN: frozenset[str] = frozenset(
    {
        "oracle",
        "oracle-only",
        "harbor-only oracle",
        "harbor-only oracle validation",
        "harbor-only oracle validation; no upstream comparison",
    }
)


@dataclass(frozen=True)
class ParsedScore:
    raw: str
    mean: Decimal
    mean_decimals: int  # signed decimal places (-exponent); negative for e.g. 1.2e2
    sem: Decimal | None
    sem_decimals: int | None
    unit: str | None
    trailing_text: str


@dataclass(frozen=True)
class SideStats:
    side: str
    raw_value: str | None
    parsed: ParsedScore | None
    run_count: int
    raw_run_count: int
    numeric_runs: tuple[Decimal, ...]
    mean: Fraction | None
    sample_sem_sq: Fraction | None
    sample_std_sq: Fraction | None
    minimum: Decimal | None
    maximum: Decimal | None
    unit: str | None
    runs_unit: str | None
    runs_source: str | None
    had_string_runs: bool
    mixed_run_units: bool
    has_invalid_runs: bool


@dataclass(frozen=True)
class ParityDiagnostic:
    level: str  # "error" | "warning" | "info"
    code: str
    check: str
    message: str
    identity_key: str  # fixed-length key bound to exact typed dependencies for this check
    entry_index: int
    metric_index: int
    side: str | None = None
    runs_key: str | None = None
    file: str = ""
    line: int | None = None
    preexisting: bool = False


@dataclass(frozen=True)
class MetricAudit:
    entry_index: int
    metric_index: int
    benchmark_name: str
    metric: str
    status: MetricStatus
    status_reason: str
    checked_fields: tuple[str, ...]
    unchecked_fields: tuple[str, ...]
    sides: dict[str, SideStats]
    ranges_overlap: bool | None
    overlap_gap: Decimal | None
    near_boundary: bool
    comparison_pair: tuple[str, str] | None
    diagnostics: list[ParityDiagnostic] = field(default_factory=list)


@dataclass(frozen=True)
class AdapterParityAudit:
    adapter_name: str
    metrics: list[MetricAudit]
    diagnostics: list[ParityDiagnostic]

    def status_counts(self) -> dict[str, int]:
        counts = {
            "PASS": 0,
            "FAIL": 0,
            "NEEDS_REVIEW": 0,
            "INSUFFICIENT_DATA": 0,
            "NOT_APPLICABLE": 0,
        }
        for m in self.metrics:
            counts[m.status] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        def _dec(v: Decimal | None) -> str | None:
            return format(v, "f") if v is not None else None

        def _frac(v: Fraction | None) -> str | None:
            return _safe_frac_str(v) if v is not None else None

        def _frac_sqrt(v: Fraction | None) -> str | None:
            return _safe_sqrt_str(v) if v is not None else None

        return {
            "adapter_name": self.adapter_name,
            "metric_count": len(self.metrics),
            "status_counts": self.status_counts(),
            "metrics": [
                {
                    "entry_index": m.entry_index,
                    "metric_index": m.metric_index,
                    "benchmark_name": m.benchmark_name,
                    "metric": m.metric,
                    "status": m.status,
                    "status_reason": m.status_reason,
                    "checked_fields": list(m.checked_fields),
                    "unchecked_fields": list(m.unchecked_fields),
                    "comparison_pair": list(m.comparison_pair) if m.comparison_pair else None,
                    "ranges_overlap": m.ranges_overlap,
                    "overlap_gap": _dec(m.overlap_gap),
                    "near_boundary": m.near_boundary,
                    "sides": {
                        k: {
                            "raw_value": s.raw_value,
                            "run_count": s.run_count,
                            "raw_run_count": s.raw_run_count,
                            "runs_source": s.runs_source,
                            "mean": _frac(s.mean),
                            "sample_sem": _frac_sqrt(s.sample_sem_sq),
                            "sample_std": _frac_sqrt(s.sample_std_sq),
                            "min": _dec(s.minimum),
                            "max": _dec(s.maximum),
                            "unit": s.unit,
                            "had_string_runs": s.had_string_runs,
                            "mixed_run_units": s.mixed_run_units,
                            "has_invalid_runs": s.has_invalid_runs,
                        }
                        for k, s in m.sides.items()
                    },
                }
                for m in self.metrics
            ],
            "diagnostics": [asdict(d) for d in self.diagnostics],
        }


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON numeric constant: {token!r}")


def _parse_json_int(token: str) -> Decimal:
    limit = sys.get_int_max_str_digits()
    digits = token.lstrip("+-")
    if limit > 0 and len(digits) > limit:
        raise ValueError(
            f"Exceeds the limit ({limit} digits) for integer string conversion"
        )
    return Decimal(token)


def load_json_exact(text: str) -> Any:
    """Parse strict RFC 8259 JSON preserving exact decimal digits on numbers."""
    return json.loads(
        text,
        parse_float=Decimal,
        parse_int=_parse_json_int,
        parse_constant=_reject_json_constant,
    )


def _safe_frac_str(val: Fraction, digits: int = 10) -> str:
    """Format a Fraction without float overflow or subnormal precision loss."""
    try:
        fv = float(val)
        if val != 0 and abs(fv) < 1e-290:
            raise OverflowError("float subnormal/underflow")
        return f"{fv:.{digits}g}"
    except OverflowError:
        with localcontext() as ctx:
            ctx.prec = max(20, digits + 6)
            return f"{Decimal(val.numerator) / Decimal(val.denominator):.{digits}g}"


def _safe_sqrt_str(val_sq: Fraction, digits: int = 10) -> str:
    """Format sqrt(val_sq) without float overflow or subnormal precision loss."""
    if val_sq < 0:
        return "NaN"
    try:
        fv = float(val_sq)
        if val_sq > 0 and fv < 1e-290:
            raise OverflowError("float subnormal/underflow")
        return f"{math.sqrt(fv):.{digits}g}"
    except OverflowError:
        with localcontext() as ctx:
            ctx.prec = max(20, digits + 6)
            return f"{(Decimal(val_sq.numerator) / Decimal(val_sq.denominator)).sqrt():.{digits}g}"


def sanitize_display_text(text: str) -> str:
    """Escape lone UTF-16 surrogates and control chars so text stays single-line UTF-8."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == "\r":
            out.append("\\r")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif 0xD800 <= code <= 0xDFFF or code < 0x20 or 0x7F <= code <= 0x9F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def format_inline_code(text: str, *, max_len: int = 200) -> str:
    """Format untrusted text as a bounded, single-line, cmark-gfm-safe inline code span.

    Respects cmark-gfm's 80-backtick code-span fence limit: if the value contains
    a run of ``>= 80`` backticks, backticks are escaped as ``\\u0060`` inside a
    single-backtick span so GFM can never break out into links or headings.
    """
    cleaned = sanitize_display_text(text)
    if len(cleaned) > max_len:
        cleaned = f"{cleaned[:max_len]}... (+{len(cleaned) - max_len} chars)"
    if cleaned == "":
        return "`(empty)`"
    max_run = max((len(m.group(0)) for m in re.finditer(r"`+", cleaned)), default=0)
    if max_run >= MAX_GFM_BACKTICK_FENCE:
        cleaned = cleaned.replace("`", "\\u0060")
        max_run = 0
    if max_run == 0 and not cleaned.startswith(" ") and not cleaned.endswith(" "):
        return f"`{cleaned}`"
    fence = "`" * (max_run + 1)
    if cleaned.strip() == "":
        return f"{fence}{cleaned}{fence}"
    return f"{fence} {cleaned} {fence}"


_fmt_inline_code = format_inline_code


def _decimal_places(val: Decimal) -> int:
    """Return signed decimal places ``-exponent`` (negative for positive exponents like ``1.2e2``)."""
    exp = val.as_tuple().exponent
    if not isinstance(exp, int):
        return 0
    return -exp


def _exponent_in_range(val: Decimal) -> bool:
    if not val.is_finite():
        return False
    exp = val.as_tuple().exponent
    return isinstance(exp, int) and abs(exp) <= MAX_ABS_EXPONENT and abs(val.adjusted()) <= MAX_ABS_EXPONENT


def _exact_decimal_diff(a: Decimal, b: Decimal) -> Decimal:
    """Compute exact ``a - b`` without default 28-digit Decimal precision truncation."""
    exp_a = a.as_tuple().exponent
    exp_b = b.as_tuple().exponent
    assert isinstance(exp_a, int) and isinstance(exp_b, int)
    prec = max(
        28,
        len(a.as_tuple().digits) + len(b.as_tuple().digits) + abs(exp_a - exp_b) + 4,
    )
    with localcontext() as ctx:
        ctx.prec = prec
        return a - b


def _parse_score_detail(raw: Any) -> tuple[ParsedScore | None, str | None]:
    """Parse scalar or ``mean ± sem`` in O(n) time, returning ``(parsed, error_kind)``."""
    if raw is None or isinstance(raw, (bool, list, dict)):
        return None, "format"
    text = str(raw).strip()
    if not text or "\n" in text or "\r" in text:
        return None, "format"

    m_mean = _NUM_PREFIX_RE.match(text)
    if not m_mean:
        return None, "format"
    mean_str = m_mean.group(0)
    rest = text[m_mean.end() :]

    mean_unit: str | None = None
    sem_str: str | None = None
    sem_unit: str | None = None

    rest_no_ws = rest.lstrip()
    if rest_no_ws.startswith("%"):
        mean_unit = "%"
        rest = rest_no_ws[1:]
        rest_no_ws = rest.lstrip()

    sep_len = 0
    if rest_no_ws.startswith("±"):
        sep_len = 1
    elif rest_no_ws.startswith("+/-"):
        sep_len = 3

    if sep_len > 0:
        after_sep = rest_no_ws[sep_len:].lstrip()
        m_sem = _NUM_PREFIX_RE.match(after_sep)
        if not m_sem:
            return None, "format"
        sem_str = m_sem.group(0)
        rest = after_sep[m_sem.end() :]
        rest_no_ws = rest.lstrip()
        if rest_no_ws.startswith("%"):
            sem_unit = "%"
            rest = rest_no_ws[1:]

    if rest and not rest[0].isspace():
        return None, "format"
    trailing = rest.strip()
    if _BROKEN_PM_RE.search(trailing):
        return None, "format"

    try:
        mean = Decimal(mean_str)
        sem = Decimal(sem_str) if sem_str is not None else None
    except InvalidOperation:
        # Tokens already matched valid numeric syntax (_NUM_PREFIX_RE); InvalidOperation here
        # indicates an out-of-range exponent such as 1e9999999999999999999999.
        return None, "range"
    if not _exponent_in_range(mean) or (sem is not None and not _exponent_in_range(sem)):
        return None, "range"

    return (
        ParsedScore(
            raw=text,
            mean=mean,
            mean_decimals=_decimal_places(mean),
            sem=sem,
            sem_decimals=_decimal_places(sem) if sem is not None else None,
            unit=mean_unit or sem_unit,
            trailing_text=trailing,
        ),
        None,
    )


def parse_score_string(raw: Any) -> ParsedScore | None:
    """Parse scalar or ``mean ± sem`` strings (including scientific notation) in O(n) time."""
    parsed, _ = _parse_score_detail(raw)
    return parsed


def _to_fraction(val: Decimal) -> Fraction:
    return Fraction(val)


def _rounding_interval(displayed: Decimal, decimals: int) -> tuple[Fraction, Fraction]:
    """Closed outer envelope ``[d - 0.5*10^-k, d + 0.5*10^-k]`` for necessary bounds."""
    d_frac = _to_fraction(displayed)
    half_ulp = Fraction(1, 2) * (Fraction(10) ** (-decimals))
    return (d_frac - half_ulp, d_frac + half_ulp)


def _exact_round_matches(actual: Fraction, displayed: Decimal, decimals: int) -> bool:
    """Return True iff exact ``actual`` rounds to ``displayed`` under HALF_UP or HALF_EVEN."""
    scale = Fraction(10) ** decimals
    scaled = actual * scale
    target = int((_to_fraction(displayed) * scale).__round__())
    q, r = divmod(scaled.numerator, scaled.denominator)
    twice_r = 2 * r
    denom = scaled.denominator
    if twice_r < denom:
        return q == target
    if twice_r > denom:
        return (q + 1) == target
    half_up = (q + 1) if scaled >= 0 else q
    half_even = q if (q % 2 == 0) else (q + 1)
    return target in (half_up, half_even)


def _exact_nonneg_sqrt_round_matches(
    actual_sq: Fraction, displayed: Decimal, decimals: int
) -> bool:
    """Check whether ``sqrt(actual_sq)`` rounds to ``displayed`` without computing sqrt."""
    if displayed < 0:
        return False
    scale = Fraction(10) ** decimals
    target_int = int((_to_fraction(displayed) * scale).__round__())
    lo = Fraction(max(0, 2 * target_int - 1), 2) / scale
    hi = Fraction(2 * target_int + 1, 2) / scale
    lo_sq = lo * lo
    hi_sq = hi * hi
    if lo_sq < actual_sq < hi_sq:
        return True
    if actual_sq == lo_sq:
        return True
    if actual_sq == hi_sq:
        return target_int % 2 == 0
    return False


def _mean_necessary_bound_holds(
    runs: list[tuple[Decimal, int]], displayed: Decimal, decimals: int
) -> bool:
    """Necessary (not sufficient) check: could independent input rounding explain mean?"""
    n = len(runs)
    lo_sum = Fraction(0)
    hi_sum = Fraction(0)
    for v, d in runs:
        r_lo, r_hi = _rounding_interval(v, d)
        lo_sum += r_lo
        hi_sum += r_hi
    disp_lo, disp_hi = _rounding_interval(displayed, decimals)
    return (hi_sum / n) >= disp_lo and disp_hi >= (lo_sum / n)


def _compute_exact_stats(
    values: list[Decimal],
) -> tuple[Fraction | None, Fraction | None, Fraction | None]:
    """Return ``(exact_mean, exact_sample_sem_sq, exact_sample_std_sq)``."""
    n = len(values)
    if n == 0:
        return None, None, None
    fracs = [_to_fraction(v) for v in values]
    total = sum(fracs, Fraction(0))
    mean = total / n
    if n < 2:
        return mean, None, None
    ss_num = sum((n * x - total) ** 2 for x in fracs)
    std_sq = ss_num / (n * n * (n - 1))
    sem_sq = std_sq / n
    return mean, sem_sq, std_sq


def _parse_runs(raw_runs: Any) -> tuple[list[tuple[Decimal, int]], str | None, bool, bool, int]:
    """Return ``(parsed_runs, uniform_unit, had_string_runs, mixed_units, bad_count)`` in O(n)."""
    if not isinstance(raw_runs, list):
        return [], None, False, False, 0
    parsed: list[tuple[Decimal, int]] = []
    units: set[str | None] = set()
    had_string = False
    bad = 0
    for item in raw_runs:
        if isinstance(item, bool) or item is None:
            bad += 1
            continue
        if isinstance(item, (Decimal, int, float)):
            dval = item if isinstance(item, Decimal) else Decimal(str(item))
            if not _exponent_in_range(dval):
                bad += 1
                continue
            parsed.append((dval, _decimal_places(dval)))
            units.add(None)
        elif isinstance(item, str):
            had_string = True
            s = item.strip()
            item_unit: str | None = None
            if s.endswith("%"):
                item_unit = "%"
                s = s[:-1].rstrip()
            if not _NUM_EXACT_RE.match(s):
                bad += 1
                continue
            try:
                dval = Decimal(s)
            except InvalidOperation:
                bad += 1
                continue
            if not _exponent_in_range(dval):
                bad += 1
                continue
            parsed.append((dval, _decimal_places(dval)))
            units.add(item_unit)
        else:
            bad += 1
    mixed_units = len(units) > 1
    uniform_unit = next(iter(units)) if len(units) == 1 else None
    return parsed, uniform_unit, had_string, mixed_units, bad


def _hash_canonical_value(value: Any) -> str:
    """Iterative, depth-unbounded, type- and Decimal-exponent-preserving SHA-256 digest."""
    hasher = hashlib.sha256()
    stack: list[Any] = [value]
    _LIST_END = object()
    _DICT_END = object()
    while stack:
        cur = stack.pop()
        if cur is _LIST_END:
            hasher.update(b"]")
        elif cur is _DICT_END:
            hasher.update(b"}")
        elif cur is None:
            hasher.update(b"N;")
        elif isinstance(cur, bool):
            hasher.update(b"B1;" if cur else b"B0;")
        elif isinstance(cur, Decimal):
            # str(Decimal) preserves exact sign, significant digits, and exponent,
            # and stays compact even for 1e50000.
            b = str(cur).encode("utf-8")
            hasher.update(f"D{len(b)}:".encode("ascii"))
            hasher.update(b)
            hasher.update(b";")
        elif isinstance(cur, int):
            b = str(cur).encode("ascii")
            hasher.update(f"I{len(b)}:".encode("ascii"))
            hasher.update(b)
            hasher.update(b";")
        elif isinstance(cur, float):
            b = repr(cur).encode("ascii")
            hasher.update(f"F{len(b)}:".encode("ascii"))
            hasher.update(b)
            hasher.update(b";")
        elif isinstance(cur, str):
            b = cur.encode("utf-8", errors="surrogatepass")
            hasher.update(f"S{len(b)}:".encode("ascii"))
            hasher.update(b)
            hasher.update(b";")
        elif isinstance(cur, list):
            hasher.update(f"L{len(cur)}[".encode("ascii"))
            stack.append(_LIST_END)
            for item in reversed(cur):
                stack.append(item)
        elif isinstance(cur, dict):
            items = sorted(cur.items(), key=lambda kv: str(kv[0]))
            hasher.update(f"M{len(items)}{{".encode("ascii"))
            stack.append(_DICT_END)
            for k, v in reversed(items):
                stack.append(v)
                stack.append(str(k))
        else:
            b = f"{type(cur).__name__}:{cur}".encode("utf-8", errors="surrogatepass")
            hasher.update(f"O{len(b)}:".encode("ascii"))
            hasher.update(b)
            hasher.update(b";")
    return hasher.hexdigest()[:32]


def _inspect_runs_fields(
    metric: dict[str, Any], side: str
) -> tuple[str | None, list[tuple[str, Any]], str | None]:
    """Inspect ``<side>_runs`` and ``<side>_trials`` separating schema errors from legacy aliases.

    Returns ``(selected_key, malformed_keys, dual_state)`` where ``dual_state`` is
    ``"conflict"`` when both keys are lists with differing content, ``"duplicate"``
    when both are non-empty lists with identical typed content, or ``None``.
    """
    runs_key = f"{side}_runs"
    trials_key = f"{side}_trials"
    has_runs = runs_key in metric
    has_trials = trials_key in metric
    runs_val = metric.get(runs_key) if has_runs else None
    trials_val = metric.get(trials_key) if has_trials else None

    malformed: list[tuple[str, Any]] = []
    if has_runs and runs_val is not None and not isinstance(runs_val, list):
        malformed.append((runs_key, runs_val))
    if has_trials and trials_val is not None and not isinstance(trials_val, list):
        malformed.append((trials_key, trials_val))
    if has_runs and runs_val is None and isinstance(trials_val, list) and len(trials_val) > 0:
        malformed.append((runs_key, None))

    if malformed:
        return malformed[0][0], malformed, None

    if isinstance(runs_val, list) and isinstance(trials_val, list):
        if _hash_canonical_value(runs_val) == _hash_canonical_value(trials_val):
            return runs_key, [], ("duplicate" if len(runs_val) > 0 else None)
        return runs_key, [], "conflict"

    if isinstance(runs_val, list):
        return runs_key, [], None
    if isinstance(trials_val, list):
        return trials_key, [], None
    return None, [], None


def _select_comparison_pair(present_sides: list[str]) -> tuple[str, str] | None:
    """Select the primary parity comparison pair from canonical sides only.

    Auxiliary ablation sides (``original_json``, ``original_llm``) are still
    audited individually for arithmetic, but never substitute for a missing
    primary baseline.
    """
    if len(present_sides) < 2:
        return None
    if "harbor" in present_sides:
        for candidate in ("original", "tb_adapter"):
            if candidate in present_sides:
                return (candidate, "harbor")
    if "original" in present_sides and "tb_adapter" in present_sides:
        return ("original", "tb_adapter")
    return None


hash_canonical_value = _hash_canonical_value


def _entry_identity_digest(entry: dict[str, Any]) -> str:
    """Precompute a constant-size digest for entry-level metadata once per entry."""
    return _hash_canonical_value(
        {
            "agent": entry.get("agent"),
            "model": entry.get("model"),
            "date": entry.get("date"),
        }
    )


def _make_identity_key(
    code: str,
    adapter_name: str,
    entry_digest: str,
    metric_digest: str,
    rel_file: str,
    *,
    side: str | None = None,
    dep_payload: Any = None,
) -> str:
    """Build a constant-size identity key bound strictly to this diagnostic's dependencies."""
    dep_digest = _hash_canonical_value(dep_payload)
    key_digest = _hash_canonical_value(
        {
            "code": code,
            "adapter": adapter_name,
            "file": rel_file,
            "entry": entry_digest,
            "metric": metric_digest,
            "side": side,
            "dep": dep_digest,
        }
    )[:24]
    return f"{code}|{side or ''}|{key_digest}"


def _metric_implies_percent(metric_name: str, parsed: ParsedScore) -> bool:
    if parsed.unit == "%":
        return True
    low = metric_name.lower()
    return "%" in low or "percent" in low or "rate" in low


def _entry_is_oracle_metadata(entry: dict[str, Any]) -> bool:
    """Return True only when explicit oracle agent or exact affirmative parity_between is set."""
    raw_agent = entry.get("agent")
    if isinstance(raw_agent, str):
        if raw_agent.strip().lower().split("@", 1)[0].strip() == "oracle":
            return True
    raw_between = entry.get("parity_between")
    if isinstance(raw_between, str):
        return raw_between.strip().lower() in _EXACT_ORACLE_BETWEEN
    return False


def _is_oracle_only_entry(entry: dict[str, Any], present_sides: list[str]) -> bool:
    return present_sides == ["harbor"] and _entry_is_oracle_metadata(entry)


def _is_valid_declared_runs(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, Decimal)):
        return False
    if isinstance(val, Decimal):
        if not val.is_finite() or not _exponent_in_range(val):
            return False
        return val >= 0 and val == val.to_integral_value()
    return val >= 0


def audit_parity_data(
    adapter_name: str,
    entries: list[dict[str, Any]],
    *,
    rel_file: str = "",
    key_lines: dict[tuple[Any, ...], int] | None = None,
) -> AdapterParityAudit:
    """Audit parsed ``parity_experiment.json`` entries with exact Fraction math."""
    lines = key_lines or {}
    metric_audits: list[MetricAudit] = []
    all_diags: list[ParityDiagnostic] = []

    for eidx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        entry_digest = _entry_identity_digest(entry)
        entry_is_oracle = _entry_is_oracle_metadata(entry)
        declared_key: str | None = None
        declared_runs: Any = None
        if entry.get("number_of_runs") is not None:
            declared_key = "number_of_runs"
            declared_runs = entry.get("number_of_runs")
        elif entry.get("number_of_trials") is not None:
            declared_key = "number_of_trials"
            declared_runs = entry.get("number_of_trials")
        declared_valid = declared_key is not None and _is_valid_declared_runs(declared_runs)
        declared_disp = _fmt_inline_code(str(declared_runs), max_len=40) if declared_valid else ""
        metrics = entry.get("metrics") or []
        if not isinstance(metrics, list):
            continue

        for midx, m in enumerate(metrics):
            if not isinstance(m, dict):
                continue
            metric_name = str(m.get("metric", "unnamed"))
            benchmark_name = str(m.get("benchmark_name", ""))
            metric_digest = _hash_canonical_value(
                {"benchmark": m.get("benchmark_name"), "metric": m.get("metric")}
            )
            ctx = f"Entry {eidx}, metric {midx} ({_fmt_inline_code(metric_name)})"
            diags: list[ParityDiagnostic] = []
            side_stats: dict[str, SideStats] = {}
            present_sides: list[str] = []
            checked: list[str] = []
            unchecked: list[str] = []

            def add_diag(
                level: str,
                code: str,
                check: str,
                message: str,
                *,
                side: str | None = None,
                runs_key: str | None = None,
                dep: Any = None,
                line: int | None = None,
            ) -> None:
                diags.append(
                    ParityDiagnostic(
                        level=level,
                        code=code,
                        check=check,
                        message=message,
                        identity_key=_make_identity_key(
                            code,
                            adapter_name,
                            entry_digest,
                            metric_digest,
                            rel_file,
                            side=side,
                            dep_payload=dep,
                        ),
                        entry_index=eidx,
                        metric_index=midx,
                        side=side,
                        runs_key=runs_key,
                        file=rel_file,
                        line=line,
                    )
                )

            side_runs_raw: dict[str, Any] = {}

            for side in SIDE_ORDER:
                runs_key, malformed_runs, dual_state = _inspect_runs_fields(m, side)
                has_val_key = side in m and m.get(side) is not None
                raw_runs = m.get(runs_key) if (runs_key and not malformed_runs and dual_state != "conflict") else None
                has_runs_data = isinstance(raw_runs, list)
                if not has_val_key and not has_runs_data and not malformed_runs and dual_state != "conflict":
                    continue
                present_sides.append(side)
                side_runs_raw[side] = raw_runs

                raw_val = None if not has_val_key else str(m.get(side))
                parsed, parse_err = _parse_score_detail(m.get(side)) if has_val_key else (None, None)
                side_line = lines.get((eidx, "metrics", midx, side)) or (
                    lines.get((eidx, "metrics", midx, runs_key)) if runs_key else None
                )

                raw_score_dep = m.get(side) if side in m else ["absent"]
                if has_val_key and parsed is None:
                    if parse_err == "range":
                        add_diag(
                            "error",
                            "ADP-STATS-FORMAT",
                            "ADP-STATS: score out of supported range",
                            f"{ctx}: `{side}` value {_fmt_inline_code(raw_val or '')} exceeds supported exponent/precision range (±{MAX_ABS_EXPONENT}).",
                            side=side,
                            dep={"raw": raw_score_dep, "kind": "range"},
                            line=side_line,
                        )
                    else:
                        add_diag(
                            "error",
                            "ADP-STATS-FORMAT",
                            "ADP-STATS: unparseable score",
                            f"{ctx}: `{side}` value {_fmt_inline_code(raw_val or '')} cannot be parsed as a scalar or `mean ± sem`.",
                            side=side,
                            dep={"raw": raw_score_dep, "kind": "format"},
                            line=side_line,
                        )
                elif parsed is not None and parsed.sem is not None and parsed.sem < 0:
                    add_diag(
                        "error",
                        "ADP-STATS-FORMAT",
                        "ADP-STATS: negative SEM",
                        f"{ctx}: `{side}` value {_fmt_inline_code(raw_val or '')} reports a negative SEM {_fmt_inline_code(str(parsed.sem))}.",
                        side=side,
                        dep={"sem": parsed.sem, "kind": "negative_sem"},
                        line=side_line,
                    )
                elif parsed is not None and parsed.trailing_text:
                    add_diag(
                        "warning",
                        "ADP-STATS-TRAILING-PROSE",
                        "ADP-STATS: trailing prose in score",
                        f"{ctx}: `{side}` value {_fmt_inline_code(raw_val or '')} includes trailing text {_fmt_inline_code(parsed.trailing_text)}.",
                        side=side,
                        dep={"raw": raw_score_dep},
                        line=side_line,
                    )

                for bad_key, bad_val in malformed_runs:
                    got_desc = "null (conflicting with populated legacy trials)" if bad_val is None else type(bad_val).__name__
                    add_diag(
                        "error",
                        "ADP-STATS-RUN-ARRAY",
                        "ADP-STATS: invalid run array field",
                        f"{ctx}: `{bad_key}` must be a JSON array of numbers, got {got_desc}.",
                        side=side,
                        runs_key=bad_key,
                        dep={"key": bad_key, "val": bad_val},
                        line=lines.get((eidx, "metrics", midx, bad_key)),
                    )

                if dual_state == "conflict":
                    rk_canon, rk_legacy = f"{side}_runs", f"{side}_trials"
                    add_diag(
                        "error",
                        "ADP-STATS-RUN-CONFLICT",
                        "ADP-STATS: conflicting runs and trials arrays",
                        f"{ctx}: both `{rk_canon}` and legacy `{rk_legacy}` are present with different values.",
                        side=side,
                        runs_key=rk_canon,
                        dep={"runs": m.get(rk_canon), "trials": m.get(rk_legacy)},
                        line=lines.get((eidx, "metrics", midx, rk_canon)),
                    )
                elif dual_state == "duplicate":
                    rk_canon, rk_legacy = f"{side}_runs", f"{side}_trials"
                    add_diag(
                        "warning",
                        "ADP-STATS-DUPLICATE-RUNS",
                        "ADP-STATS: duplicate legacy trials array",
                        f"{ctx}: legacy `{rk_legacy}` duplicates `{rk_canon}`; remove `{rk_legacy}`.",
                        side=side,
                        runs_key=rk_legacy,
                        dep={"runs": m.get(rk_canon)},
                        line=lines.get((eidx, "metrics", midx, rk_legacy)),
                    )

                parsed_runs, runs_unit, had_str, mixed_units, bad_count = _parse_runs(raw_runs)
                raw_run_count = len(raw_runs) if isinstance(raw_runs, list) else 0
                has_invalid_runs = bool(malformed_runs) or dual_state == "conflict" or bad_count > 0 or mixed_units

                if bad_count > 0:
                    add_diag(
                        "error",
                        "ADP-STATS-RUN-VALUE",
                        "ADP-STATS: invalid run entry",
                        f"{ctx}: `{runs_key}` contains {bad_count} non-numeric, non-finite, or out-of-range value(s).",
                        side=side,
                        runs_key=runs_key,
                        dep={"runs": raw_runs},
                        line=lines.get((eidx, "metrics", midx, runs_key)),
                    )
                if mixed_units:
                    add_diag(
                        "error",
                        "ADP-STATS-MIXED-RUN-UNITS",
                        "ADP-STATS: mixed units in run array",
                        f"{ctx}: `{runs_key}` mixes percent-suffixed strings and plain numbers.",
                        side=side,
                        runs_key=runs_key,
                        dep={"runs": raw_runs},
                        line=lines.get((eidx, "metrics", midx, runs_key)),
                    )
                elif had_str:
                    add_diag(
                        "warning",
                        "ADP-STATS-RUN-TYPE",
                        "ADP-STATS: string-typed run entries",
                        f"{ctx}: `{runs_key}` stores numbers as strings instead of JSON numbers.",
                        side=side,
                        runs_key=runs_key,
                        dep={"runs": raw_runs},
                        line=lines.get((eidx, "metrics", midx, runs_key)),
                    )

                if (
                    isinstance(raw_runs, list)
                    and declared_valid
                    and declared_key is not None
                    and len(raw_runs) != declared_runs
                ):
                    add_diag(
                        "warning",
                        "ADP-PARITY-RUN-COUNT",
                        "ADP-PARITY: run count mismatch",
                        f"{ctx}: `{runs_key}` has {len(raw_runs)} entries, declared `{declared_key}` is {declared_disp}.",
                        side=side,
                        runs_key=runs_key,
                        dep={"runs_key": runs_key, "len": len(raw_runs), "declared": declared_runs},
                        line=lines.get((eidx, "metrics", midx, runs_key)),
                    )

                if has_invalid_runs:
                    vals: list[Decimal] = []
                    mean = sem_sq = std_sq = None
                    if mixed_units:
                        reason = "mixed_units"
                    elif dual_state == "conflict":
                        reason = "conflicting_runs"
                    else:
                        reason = "invalid_runs"
                    unchecked.append(f"{side}.mean:{reason}")
                    unchecked.append(f"{side}.sem:{reason}")
                else:
                    vals = [v for v, _ in parsed_runs]
                    mean, sem_sq, std_sq = _compute_exact_stats(vals)

                if (
                    parsed is not None
                    and (parsed.sem is None or parsed.sem >= 0)
                    and mean is not None
                    and len(vals) >= 1
                    and not has_invalid_runs
                ):
                    all_unit_interval = all(Fraction(0) <= Fraction(v) <= Fraction(1) for v in vals)
                    explicit_pct_scale = parsed.unit == "%" and parsed.mean > Decimal(0)
                    inferred_pct_scale = _metric_implies_percent(metric_name, parsed) and parsed.mean > Decimal(1)
                    is_unit_pct_scale = (
                        runs_unit is None
                        and all_unit_interval
                        and (explicit_pct_scale or inferred_pct_scale)
                        and _exact_round_matches(mean * 100, parsed.mean, parsed.mean_decimals)
                    )
                    if is_unit_pct_scale:
                        add_diag(
                            "error",
                            "ADP-STATS-SCALE-100X",
                            "ADP-STATS: 100x unit-scale mismatch",
                            (
                                f"{ctx}: `{side}` reports {_fmt_inline_code(parsed.raw)} (percentage scale) "
                                f"while `{runs_key}` is on [0, 1] fraction scale (mean={_safe_frac_str(mean, 4)})."
                            ),
                            side=side,
                            runs_key=runs_key,
                            dep={
                                "mean": parsed.mean,
                                "unit": parsed.unit,
                                "runs": raw_runs,
                            },
                            line=side_line,
                        )
                        checked.append(f"{side}.scale")
                        if parsed.sem is not None and sem_sq is not None and parsed.sem_decimals is not None:
                            checked.append(f"{side}.sem")
                            if not _exact_nonneg_sqrt_round_matches(
                                sem_sq * 10000, parsed.sem, parsed.sem_decimals
                            ):
                                add_diag(
                                    "error",
                                    "ADP-STATS-SEM",
                                    "ADP-STATS: sample SEM mismatch",
                                    f"{ctx}: `{side}` scaled SEM {parsed.sem} does not match 100x recomputed SEM.",
                                    side=side,
                                    runs_key=runs_key,
                                    dep={"sem": parsed.sem, "scaled": 100, "runs": raw_runs},
                                    line=side_line,
                                )
                        elif parsed.sem is None:
                            unchecked.append(f"{side}.sem:not_reported")
                        elif len(vals) < 2:
                            unchecked.append(f"{side}.sem:single_run")
                    else:
                        if (parsed.unit == "%" and runs_unit is None) or (
                            parsed.unit is None and runs_unit == "%"
                        ):
                            add_diag(
                                "warning",
                                "ADP-STATS-UNIT",
                                "ADP-STATS: mixed percent unit",
                                f"{ctx}: `{side}` summary and `{runs_key}` mix `%` and plain numbers.",
                                side=side,
                                runs_key=runs_key,
                                dep={"summary_unit": parsed.unit, "runs_unit": runs_unit},
                                line=side_line,
                            )

                        checked.append(f"{side}.mean")
                        if not _exact_round_matches(mean, parsed.mean, parsed.mean_decimals):
                            if _mean_necessary_bound_holds(parsed_runs, parsed.mean, parsed.mean_decimals):
                                add_diag(
                                    "info",
                                    "ADP-STATS-MEAN-NEEDS-UNROUNDED",
                                    "ADP-STATS: mean differs from rounded run array",
                                    (
                                        f"{ctx}: `{side}` reports mean {parsed.mean} vs {_safe_frac_str(mean, 6)} "
                                        f"from `{runs_key}`; unrounded runs required to confirm."
                                    ),
                                    side=side,
                                    runs_key=runs_key,
                                    dep={"mean": parsed.mean, "runs": raw_runs},
                                    line=side_line,
                                )
                            else:
                                add_diag(
                                    "error",
                                    "ADP-STATS-MEAN",
                                    "ADP-STATS: mean mismatch",
                                    (
                                        f"{ctx}: `{side}` reports mean {parsed.mean}, "
                                        f"recomputed {_safe_frac_str(mean, 6)} from `{runs_key}`."
                                    ),
                                    side=side,
                                    runs_key=runs_key,
                                    dep={"mean": parsed.mean, "runs": raw_runs},
                                    line=side_line,
                                )

                        if parsed.sem is not None and sem_sq is not None and parsed.sem_decimals is not None:
                            checked.append(f"{side}.sem")
                            if not _exact_nonneg_sqrt_round_matches(
                                sem_sq, parsed.sem, parsed.sem_decimals
                            ):
                                if std_sq is not None and _exact_nonneg_sqrt_round_matches(
                                    std_sq, parsed.sem, parsed.sem_decimals
                                ):
                                    add_diag(
                                        "error",
                                        "ADP-STATS-STD-NOT-SEM",
                                        "ADP-STATS: sample std reported instead of SEM",
                                        (
                                            f"{ctx}: `{side}` reports ± {parsed.sem}, matching sample std "
                                            f"{_safe_sqrt_str(std_sq, 6)} rather than sample SEM "
                                            f"{_safe_sqrt_str(sem_sq, 6)}."
                                        ),
                                        side=side,
                                        runs_key=runs_key,
                                        dep={"sem": parsed.sem, "runs": raw_runs},
                                        line=side_line,
                                    )
                                else:
                                    add_diag(
                                        "error",
                                        "ADP-STATS-SEM",
                                        "ADP-STATS: sample SEM mismatch",
                                        (
                                            f"{ctx}: `{side}` reports SEM {parsed.sem}, "
                                            f"recomputed {_safe_sqrt_str(sem_sq, 6)} "
                                            f"(std={_safe_sqrt_str(std_sq, 6)}) from `{runs_key}`."
                                        ),
                                        side=side,
                                        runs_key=runs_key,
                                        dep={"sem": parsed.sem, "runs": raw_runs},
                                        line=side_line,
                                    )
                        elif parsed.sem is None:
                            unchecked.append(f"{side}.sem:not_reported")
                        elif len(vals) < 2:
                            unchecked.append(f"{side}.sem:single_run")
                elif not has_invalid_runs:
                    if len(vals) == 0:
                        unchecked.append(f"{side}.mean:no_runs")
                        unchecked.append(f"{side}.sem:no_runs")
                    elif parsed is None:
                        unchecked.append(f"{side}.mean:unparseable_or_missing_score")
                        unchecked.append(f"{side}.sem:unparseable_or_missing_score")
                    elif parsed.sem is not None and parsed.sem < 0:
                        unchecked.append(f"{side}.mean:invalid_score")
                        unchecked.append(f"{side}.sem:negative_sem")

                side_stats[side] = SideStats(
                    side=side,
                    raw_value=raw_val,
                    parsed=parsed,
                    run_count=len(vals),
                    raw_run_count=raw_run_count,
                    numeric_runs=tuple(vals),
                    mean=mean,
                    sample_sem_sq=sem_sq,
                    sample_std_sq=std_sq,
                    minimum=min(vals) if vals else None,
                    maximum=max(vals) if vals else None,
                    unit=(parsed.unit if parsed else None) or runs_unit,
                    runs_unit=runs_unit,
                    runs_source=runs_key if has_runs_data else None,
                    had_string_runs=had_str,
                    mixed_run_units=mixed_units,
                    has_invalid_runs=has_invalid_runs,
                )

            # Determine primary comparison pair from declared sides BEFORE filtering by run availability,
            # so a missing/null primary baseline cannot be silently replaced by an auxiliary experiment.
            pair = _select_comparison_pair(present_sides)
            ranges_overlap: bool | None = None
            overlap_gap: Decimal | None = None
            near_boundary = False
            has_unverified_mean = any(d.code == "ADP-STATS-MEAN-NEEDS-UNROUNDED" for d in diags)
            pair_verified = False
            if pair is not None:
                sa_ok = (
                    f"{pair[0]}.mean" in checked or f"{pair[0]}.scale" in checked
                ) and f"{pair[0]}.sem" in checked
                sb_ok = (
                    f"{pair[1]}.mean" in checked or f"{pair[1]}.scale" in checked
                ) and f"{pair[1]}.sem" in checked
                pair_verified = sa_ok and sb_ok

            overlap_caveats: list[str] = []
            if has_unverified_mean:
                overlap_caveats.append("reported mean requires unrounded runs")
            if not pair_verified:
                overlap_caveats.append(
                    "compared sides are missing reported mean ± sample SEM summaries"
                )

            if pair is not None:
                sa, sb = side_stats[pair[0]], side_stats[pair[1]]
                sa_summary_unit = sa.parsed.unit if sa.parsed is not None else None
                sb_summary_unit = sb.parsed.unit if sb.parsed is not None else None
                summary_unit_mismatch = (
                    sa.parsed is not None
                    and sb.parsed is not None
                    and sa_summary_unit != sb_summary_unit
                )
                sa_has_valid_runs = not sa.has_invalid_runs and sa.run_count >= 1
                sb_has_valid_runs = not sb.has_invalid_runs and sb.run_count >= 1
                runs_unit_mismatch = (
                    sa_has_valid_runs
                    and sb_has_valid_runs
                    and sa.runs_unit != sb.runs_unit
                )
                if summary_unit_mismatch or runs_unit_mismatch:
                    if sa.has_invalid_runs or sb.has_invalid_runs:
                        unchecked.append("ranges_overlap:invalid_runs")
                    elif sa.run_count >= 2 and sb.run_count >= 2:
                        unchecked.append("ranges_overlap:unit_mismatch")
                    else:
                        unchecked.append("ranges_overlap:fewer_than_two_runs")
                    sa_sum_disp = (
                        (sa_summary_unit or "plain") if sa.parsed is not None else "n/a"
                    )
                    sb_sum_disp = (
                        (sb_summary_unit or "plain") if sb.parsed is not None else "n/a"
                    )
                    sa_run_disp = (
                        (sa.runs_unit or "plain") if sa_has_valid_runs else "n/a"
                    )
                    sb_run_disp = (
                        (sb.runs_unit or "plain") if sb_has_valid_runs else "n/a"
                    )
                    add_diag(
                        "error",
                        "ADP-STATS-UNIT-MISMATCH",
                        "ADP-STATS: mismatched units across compared sides",
                        (
                            f"{ctx}: `{pair[0]}` (summary={sa_sum_disp}, "
                            f"runs={sa_run_disp}) and `{pair[1]}` "
                            f"(summary={sb_sum_disp}, "
                            f"runs={sb_run_disp}) use mismatched units."
                        ),
                        dep={
                            "pair": list(pair),
                            "units": [
                                sa_summary_unit if sa.parsed is not None else "absent",
                                sa.runs_unit if sa_has_valid_runs else "absent",
                                sb_summary_unit if sb.parsed is not None else "absent",
                                sb.runs_unit if sb_has_valid_runs else "absent",
                            ],
                        },
                        line=lines.get((eidx, "metrics", midx)),
                    )
                elif sa.has_invalid_runs or sb.has_invalid_runs:
                    unchecked.append("ranges_overlap:invalid_runs")
                elif sa.run_count >= 2 and sb.run_count >= 2:
                    checked.append("ranges_overlap")
                    assert sa.maximum is not None and sa.minimum is not None
                    assert sb.maximum is not None and sb.minimum is not None
                    strict_overlap = sa.maximum >= sb.minimum and sb.maximum >= sa.minimum
                    ranges_overlap = strict_overlap
                    if not strict_overlap:
                        if sb.minimum > sa.maximum:
                            overlap_gap = _exact_decimal_diff(sb.minimum, sa.maximum)
                            gap_frac = Fraction(sb.minimum) - Fraction(sa.maximum)
                        else:
                            overlap_gap = _exact_decimal_diff(sa.minimum, sb.maximum)
                            gap_frac = Fraction(sa.minimum) - Fraction(sb.maximum)
                        near_boundary = gap_frac <= NEAR_BOUNDARY_EPSILON_FRAC
                        caveat_suffix = (
                            f" ({'; '.join(overlap_caveats)})" if overlap_caveats else ""
                        )
                        add_diag(
                            "warning",
                            "ADP-PARITY-RANGE-OVERLAP",
                            "ADP-PARITY: run-score ranges do not overlap",
                            (
                                f"{ctx}: `{pair[0]}` [{sa.minimum}, {sa.maximum}] and "
                                f"`{pair[1]}` [{sb.minimum}, {sb.maximum}] do not overlap "
                                f"(gap={overlap_gap:.3e}"
                                f"{', near boundary' if near_boundary else ''}); "
                                f"does not satisfy ADP-PARITY matching criterion — requires "
                                f"investigation and semantic review per docs/adapters.mdx"
                                f"{caveat_suffix}."
                            ),
                            dep={
                                "pair": list(pair),
                                "a_runs": side_runs_raw.get(pair[0]),
                                "b_runs": side_runs_raw.get(pair[1]),
                            },
                            line=lines.get((eidx, "metrics", midx)),
                        )
                else:
                    unchecked.append("ranges_overlap:fewer_than_two_runs")
            else:
                unchecked.append("ranges_overlap:no_comparable_pair")

            has_error = any(d.level == "error" for d in diags)
            if has_error:
                status: MetricStatus = "FAIL"
                status_reason = "one or more deterministic parity checks failed"
            elif present_sides == ["harbor"] and entry_is_oracle:
                status = "NOT_APPLICABLE"
                status_reason = "harbor-only oracle verification entry"
            elif ranges_overlap is False:
                status = "NEEDS_REVIEW"
                if overlap_caveats:
                    status_reason = (
                        "run-score ranges do not overlap (non-blocking structural warning; "
                        "semantic review required per docs/adapters.mdx); "
                        + "; ".join(overlap_caveats)
                    )
                else:
                    status_reason = (
                        "exact arithmetic checks passed, but run-score ranges do not overlap "
                        "(non-blocking structural warning; semantic review required per docs/adapters.mdx)"
                    )
            elif ranges_overlap is not True or has_unverified_mean or not pair_verified:
                status = "INSUFFICIENT_DATA"
                if has_unverified_mean:
                    status_reason = "reported mean differs from rounded run array; unrounded runs needed"
                elif not pair_verified and ranges_overlap is True:
                    status_reason = "compared sides are missing reported mean ± sample SEM summaries"
                elif pair is None:
                    status_reason = "no comparable primary pair (requires harbor with original/tb_adapter, or original with tb_adapter)"
                else:
                    status_reason = "primary comparison pair lacks >=2 valid runs on each side"
            else:
                status = "PASS"
                status_reason = "exact arithmetic and strict range-overlap checks passed"

            metric_audits.append(
                MetricAudit(
                    entry_index=eidx,
                    metric_index=midx,
                    benchmark_name=benchmark_name,
                    metric=metric_name,
                    status=status,
                    status_reason=status_reason,
                    checked_fields=tuple(checked),
                    unchecked_fields=tuple(unchecked),
                    sides=side_stats,
                    ranges_overlap=ranges_overlap,
                    overlap_gap=overlap_gap,
                    near_boundary=near_boundary,
                    comparison_pair=pair,
                    diagnostics=diags,
                )
            )
            all_diags.extend(diags)

    return AdapterParityAudit(
        adapter_name=adapter_name,
        metrics=metric_audits,
        diagnostics=all_diags,
    )


def audit_adapter_dir(adapter_dir: Path, *, rel_file: str | None = None) -> AdapterParityAudit | None:
    """Load and audit ``<adapter_dir>/parity_experiment.json`` preserving decimal digits."""
    path = adapter_dir / "parity_experiment.json"
    if not path.is_file():
        return None
    try:
        data = load_json_exact(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ArithmeticError, ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    display = rel_file or str(Path("src") / adapter_dir.name / "parity_experiment.json")
    return audit_parity_data(adapter_dir.name, data, rel_file=display)
