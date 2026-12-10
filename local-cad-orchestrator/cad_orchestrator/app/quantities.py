"""Pre-LLM parsing of number+unit phrases (e.g. 2000W → 2000 W / power)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

# SI prefix multipliers (case-sensitive where needed; we normalize separately).
_PREFIX = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "c": 1e-2,
    "d": 1e-1,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
}

# Base unit → (canonical symbol, dimension, long name)
_UNITS: dict[str, tuple[str, str, str]] = {
    # power
    "w": ("W", "power", "watts"),
    "watt": ("W", "power", "watts"),
    "watts": ("W", "power", "watts"),
    "dbm": ("dBm", "power", "dBm"),
    "dbw": ("dBW", "power", "dBW"),
    # voltage
    "v": ("V", "voltage", "volts"),
    "volt": ("V", "voltage", "volts"),
    "volts": ("V", "voltage", "volts"),
    "vdc": ("VDC", "voltage", "volts DC"),
    "vac": ("VAC", "voltage", "volts AC"),
    # current
    "a": ("A", "current", "amperes"),
    "amp": ("A", "current", "amperes"),
    "amps": ("A", "current", "amperes"),
    "ampere": ("A", "current", "amperes"),
    "amperes": ("A", "current", "amperes"),
    # resistance / impedance
    "ohm": ("Ω", "resistance", "ohms"),
    "ohms": ("Ω", "resistance", "ohms"),
    # frequency
    "hz": ("Hz", "frequency", "hertz"),
    "hertz": ("Hz", "frequency", "hertz"),
    # capacitance
    "f": ("F", "capacitance", "farads"),
    "farad": ("F", "capacitance", "farads"),
    "farads": ("F", "capacitance", "farads"),
    # inductance
    "h": ("H", "inductance", "henries"),
    "henry": ("H", "inductance", "henries"),
    "henries": ("H", "inductance", "henries"),
    # temperature (explicit forms only — bare C is ambiguous)
    "degc": ("°C", "temperature", "degrees Celsius"),
    "celsius": ("°C", "temperature", "degrees Celsius"),
    "°c": ("°C", "temperature", "degrees Celsius"),
}

_PREFIX_CHARS = "fFpPnNuUµμmcCkKMGT"

# 2000W | 2kW | 2.5 kW | 50Ω | 50 ohm | 3.3V | 144MHz | 85°C
_QTY_RE = re.compile(
    rf"""
    (?<![A-Za-z0-9._])                  # not mid-token
    (?P<number>[+-]?\d+(?:\.\d+)?)      # magnitude (allow -10dBm)
    \s*
    (?P<prefix>[{_PREFIX_CHARS}])?      # optional SI prefix
    \s*
    (?P<unit>
        dbm|dbw|vdc|vac|
        watts?|volts?|amperes?|amps?|amp|
        ohms?|Ω|ω|
        hertz|hz|
        farads?|henries?|henry|
        celsius|degc|°c|
        [wWvVaAfFhH]
    )
    (?![A-Za-z0-9_])                    # don't eat part of a word
    """,
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(frozen=True)
class Quantity:
    raw: str
    value: float
    unit: str
    dimension: str
    unit_name: str
    si_value: float
    prefix: str
    start: int
    end: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary_line(self) -> str:
        # Friendly alternate scales for common engineering units
        alts: list[str] = []
        if self.dimension == "power" and self.unit == "W":
            if self.si_value >= 1000:
                alts.append(f"{self.si_value / 1000:g} kW")
            elif self.si_value < 1:
                alts.append(f"{self.si_value * 1000:g} mW")
        if self.dimension == "frequency" and self.unit == "Hz":
            if self.si_value >= 1e9:
                alts.append(f"{self.si_value / 1e9:g} GHz")
            elif self.si_value >= 1e6:
                alts.append(f"{self.si_value / 1e6:g} MHz")
            elif self.si_value >= 1e3:
                alts.append(f"{self.si_value / 1e3:g} kHz")
        alt = f"; also {', '.join(alts)}" if alts else ""
        return (
            f'- "{self.raw}" → {self.value:g} {self.prefix}{self.unit} '
            f"({self.dimension} / {self.unit_name}; SI={self.si_value:g} {self.unit}{alt})"
        )


def _canon_unit(token: str) -> tuple[str, str, str] | None:
    key = token.strip().lower().replace(" ", "")
    # unicode ohm
    if token in {"Ω", "ω", "Ω"} or key in {"ω", "Ω"}:
        return _UNITS["ohm"]
    if key in _UNITS:
        return _UNITS[key]
    return None


def parse_quantities(text: str) -> list[Quantity]:
    """Extract number+unit phrases from free text (order of appearance, de-duped by span)."""
    if not text:
        return []
    found: list[Quantity] = []
    seen_spans: set[tuple[int, int]] = set()
    for m in _QTY_RE.finditer(text):
        span = (m.start(), m.end())
        if span in seen_spans:
            continue
        number = float(m.group("number"))
        prefix_raw = m.group("prefix") or ""
        unit_tok = m.group("unit")
        canon = _canon_unit(unit_tok)
        if canon is None:
            continue
        unit, dimension, unit_name = canon

        # Ambiguity: bare "m" prefix + "W" is milliwatts; "M"+"Hz" is megahertz.
        # For temperature °C, ignore SI prefixes.
        if unit == "°C":
            prefix_raw = ""
        # dBm / dBW are already logarithmic — no SI prefix.
        if unit in {"dBm", "dBW"}:
            prefix_raw = ""

        # Capacitance "mF" is rare; "uF"/"nF"/"pF" common. Frequency "mHz" rare vs "MHz".
        # Keep matched case for M vs m on frequency/capacitance/inductance.
        prefix_key = prefix_raw
        if prefix_raw:
            if unit in {"Hz", "F", "H", "Ω"} and prefix_raw in {"M", "m", "G", "k", "K", "n", "u", "µ", "μ", "p"}:
                # preserve case for M vs m
                if prefix_raw == "K":
                    prefix_key = "k"
            else:
                prefix_key = prefix_raw.lower() if prefix_raw.lower() in _PREFIX else prefix_raw

        mult = _PREFIX.get(prefix_key, 1.0) if prefix_key else 1.0
        # Display prefix: normalize micro
        disp_prefix = {"µ": "µ", "μ": "µ"}.get(prefix_key, prefix_key)

        qty = Quantity(
            raw=m.group(0),
            value=number,
            unit=unit,
            dimension=dimension,
            unit_name=unit_name,
            si_value=number * mult,
            prefix=disp_prefix,
            start=span[0],
            end=span[1],
        )
        found.append(qty)
        seen_spans.add(span)
    return found


def annotate_quantities(text: str) -> tuple[str, list[Quantity]]:
    """Return (message_for_llm, quantities). Original phrasing is preserved first."""
    quantities = parse_quantities(text)
    if not quantities:
        return text, []
    block = "\n".join(q.summary_line() for q in quantities)
    annotated = (
        f"{text.rstrip()}\n\n"
        "[Pre-parsed quantities — treat these as authoritative numeric constraints; "
        "do not reinterpret the raw tokens differently]\n"
        f"{block}"
    )
    return annotated, quantities


def quantities_to_jsonable(quantities: list[Quantity]) -> list[dict[str, Any]]:
    return [q.to_dict() for q in quantities]
