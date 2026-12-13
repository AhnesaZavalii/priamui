"""Перевірені правила для звичайних домашніх тварин."""

from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class PetRule:
    carrier: str
    mode: str
    aliases: tuple[str, ...]
    source: str
    checked_on: date


RULES = (
    PetRule("Wizz Air", "flight",
            ("wizz air", "wizzair", "wizz air hungary", "wizz air hungary ltd", "wizz air malta",
             "wizz air uk", "wizz air uk ltd", "wizz air abu dhabi", "wizz air malta ltd"),
            "https://ssr-weu2.wizzair.com/en-gb/help-centre/booking-information-and-services/baggage/special-baggage",
            date(2026, 12, 13)),
    PetRule("FlixBus", "bus", ("flixbus", "flix bus"),
            "https://global.flixbus.com/terms-and-conditions-of-carriage", date(2026, 12, 13)),
)


def pet_compatibility(offer):
    segments = offer.get("segments") or ()
    carriers = [(segment.get("transport_type"), segment.get("operating_operator") or segment.get("operator"))
                for segment in segments]
    if not carriers:
        carriers = [(offer["transport_type"], name) for name in re.split(r"\s*/\s*", offer.get("operator") or "")]
    rules = tuple(rule for rule in RULES if any(
        mode == rule.mode and " ".join(re.findall(r"\w+", (carrier or "").casefold())) in rule.aliases
        for mode, carrier in carriers
    ))
    if rules or offer.get("pet_friendly") is False:
        return "excluded", rules
    if offer.get("pet_friendly") is True and all(carrier for _, carrier in carriers):
        return "reported", rules
    return "conditional", rules
