"""Turns a gold signal from a source channel into the canonical TCE format.

TCE-dashboard owns order placement. This module only decides whether a post is a
complete, unambiguous new signal; anything else is skipped, never guessed.
"""
import re

GOLD = re.compile(r"(?<![A-Z0-9])(?:XAU\s*/?\s*USDT?|XAU|GOLD)(?![A-Z0-9])", re.I)
SIDE = re.compile(r"\b(BUY|LONG|SELL|SHORT)\b", re.I)
# Follow-ups repeat the prices of a signal that was already sent.
FOLLOW_UP = re.compile(
    r"\b(hit|reached|closed?|closing|cancell?(?:ed)?|results?|running|"
    r"break\s*-?\s*even|secured?|move\s+sl|update)\b",
    re.I,
)
NUMBER = r"\d+(?:\.\d+)?"
ZONE = re.compile(rf"({NUMBER})(?:\s*[-_/\u2013\u2014]+\s*({NUMBER}))?")
TARGET = re.compile(rf"\bTP\s*(?:\d\b(?!\.\d))?\s*[:=@\s-]*({NUMBER})", re.I)
STOP = re.compile(rf"\b(?:SL|STOP\s*LOSS)\s*[:=@\s-]*({NUMBER})", re.I)
PROTECTION = re.compile(r"\b(?:TP|SL|STOP\s*LOSS|TAKE\s*PROFIT)", re.I)
MAX_DISTANCE = 0.2


class NotASignal(Exception):
    pass


def _zone(first: str, second: str | None) -> list[float]:
    """4872_75 and 4872-75 are shorthand for 4872-4875."""
    if second is None:
        return [float(first)]
    whole = first.split(".")[0]
    if len(second.split(".")[0]) < len(whole):
        second = whole[: len(whole) - len(second.split(".")[0])] + second
    return [float(first), float(second)]


def to_tce_signal(text: str) -> str:
    lines = [line.strip() for line in text.replace("*", "").replace("`", "").splitlines() if line.strip()]
    head = next((i for i, line in enumerate(lines) if SIDE.search(line)), None)
    if head is None:
        raise NotASignal("no side")
    if not any(GOLD.search(line) for line in lines[: head + 1]):
        raise NotASignal("not a gold signal")
    if FOLLOW_UP.search(text):
        raise NotASignal("looks like an update of an earlier signal")
    sides = {"BUY" if s.upper() in ("BUY", "LONG") else "SELL" for s in SIDE.findall(text)}
    if len(sides) != 1:
        raise NotASignal("both sides are mentioned")
    side = sides.pop()

    targets = [float(value) for value in TARGET.findall(text)]
    stops = {float(value) for value in STOP.findall(text)}
    if not targets or len(stops) != 1:
        raise NotASignal("needs at least one TP and exactly one SL")
    stop = stops.pop()

    # The entry is the first price from the header on, before any TP or SL.
    entries = None
    for line in lines[head:]:
        cut = PROTECTION.search(line)
        match = ZONE.search(line[: cut.start()] if cut else line)
        if match:
            entries = _zone(*match.groups())
            break
        if cut:
            break
    if not entries:
        raise NotASignal("no entry price")

    # Outer edge of a zone and the second target, as this service always did.
    entry = min(entries) if side == "BUY" else max(entries)
    target = targets[1] if len(targets) > 1 else targets[0]
    ordered = stop < entry < min(targets) if side == "BUY" else max(targets) < entry < stop
    if not ordered:
        raise NotASignal("prices do not fit the side")
    if any(abs(price - entry) > entry * MAX_DISTANCE for price in (*targets, stop)):
        raise NotASignal("a price is too far from the entry")
    return f"XAUUSD {side}\nENTRY {entry:.10g}\nTP {target:.10g}\nSL {stop:.10g}"
