"""Орієнтовна вартість входу для бюджету. Це оцінка за типом місця, а не ціна з довідника.

Пріоритет джерел: ціна з довідника → «вхід безкоштовний» (OSM fee=no) → сума з поля fee в OSM →
оцінка за типом місця. Усе, крім перших двох, позначається як орієнтовне.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
import re

from services.itinerary_selection import Cost


# Типова ціна дорослого квитка в євро для європейського міста. Типи з FREE_KINDS (парки, вулиці, зовнішній огляд,
# храми, пам’ятки без підйому) зазвичай безкоштовні, якщо OSM не вказує платний вхід. Значення округлені: точна ціна залежить від закладу й сезону.
ENTRY_EUR = {
    "large_museum": 17, "museum": 12, "small_museum": 7, "palace": 20, "viewpoint": 10,
    "zoo": 22, "amusement": 55, "small_amusement": 15, "water_park": 25,
}
PAID_MINIMUM_EUR = 13
FREE_KINDS = {"landmark", "park", "street", "district", "monument", "building", "passage", "cathedral", "church"}
# Вежі й оглядові майданчики з підйомом коштують дорожче за звичайні пам’ятки.
TOWER_EUR = 15
CHILD_FREE_UNDER = 6
CHILD_SHARE = Decimal("0.5")
# Приблизні курси лише для оцінки: скільки одиниць валюти в одному євро. Платежів і конвертацій вони не стосуються.
APPROX_PER_EUR = {"EUR": Decimal(1), "USD": Decimal("1.1"), "GBP": Decimal("0.85"), "PLN": Decimal("4.3"),
                  "CZK": Decimal(25), "CHF": Decimal("0.95"), "UAH": Decimal(45)}
CURRENCY_MARKS = (("€", "EUR"), ("eur", "EUR"), ("$", "USD"), ("usd", "USD"), ("£", "GBP"), ("gbp", "GBP"),
                  ("zł", "PLN"), ("pln", "PLN"), ("kč", "CZK"), ("czk", "CZK"), ("chf", "CHF"), ("₴", "UAH"),
                  ("uah", "UAH"), ("грн", "UAH"))
# Добові витрати на одного дорослого в євро: харчування (кафе й ресторани середнього рівня) і міський транспорт.
FOOD_EUR = 35
LOCAL_TRANSPORT_EUR = 8
AMOUNT = re.compile(r"\d+(?:[.,]\d+)?")


def convert(amount, source, target):
    """Приблизне переведення суми між валютами сервісу. None, якщо валюта не підтримується."""
    if source not in APPROX_PER_EUR or target not in APPROX_PER_EUR:
        return None
    return amount / APPROX_PER_EUR[source] * APPROX_PER_EUR[target]


def tidy(amount):
    """Округлення вгору до цілого: оцінка не має виглядати точнішою за дані."""
    return amount.quantize(Decimal(1), rounding=ROUND_CEILING)


def group_units(trip):
    """Скільки «дорослих квитків» коштує вхід для групи: діти до 6 років безкоштовно, старші — половина."""
    children = sum(CHILD_SHARE for age in trip["child_ages"] if age >= CHILD_FREE_UNDER)
    return Decimal(trip["adults"]) + children


def parse_fee(text):
    """Сума й валюта з поля fee на кшталт «10-25€» або «12 EUR». Для діапазону береться верхня межа."""
    lowered = (text or "").casefold()
    currency = next((code for mark, code in CURRENCY_MARKS if mark in lowered), None)
    amounts = [Decimal(value.replace(",", ".")) for value in AMOUNT.findall(lowered)]
    return (max(amounts), currency) if amounts and currency else None


def is_tower(place):
    meta = place.get("tourism_metadata") or {}
    tags = meta.get("tags") or {}
    return (tags.get("building") == "tower" or tags.get("man_made") in {"tower", "observation_tower"}
            or "tourism.sights.tower" in meta.get("categories", ()))


def entry_cost(place, kind, trip):
    """Вартість входу для всієї групи. Завжди повертає Cost: відому, орієнтовну або «невідомо»."""
    currency = trip["currency"]
    name = place["name"]
    price = place.get("estimated_price")
    if price is not None:
        return Cost(name, "орієнтовно", price, place.get("currency"),
                    "Вхід: орієнтовно за довідником, основа ціни для групи невідома.", "tickets")
    fee = str(place.get("fee") or "").strip().lower()
    if fee == "no":
        return Cost(name, "відомо", Decimal(0), currency, "Вхід: безкоштовно.", "tickets")
    units = group_units(trip)
    declared = parse_fee(fee)
    if declared:
        amount = convert(declared[0], declared[1], currency)
        if amount is not None:
            return Cost(name, "орієнтовно", tidy(amount * units), currency,
                        f"Вхід: орієнтовно {tidy(amount * units)} {currency} для групи за даними OpenStreetMap ({place['fee']}).", "tickets")
    typical = ENTRY_EUR.get(kind, 0)
    if is_tower(place) and kind in {"landmark", "viewpoint", "building", "monument"}:
        typical = max(typical, TOWER_EUR)
    if fee and fee != "no":
        # Вхід платний за даними OSM, але суми немає: беремо типову ціну, не нижчу за мінімальну платну.
        typical = max(typical, PAID_MINIMUM_EUR)
    if kind not in ENTRY_EUR and not typical:
        free = kind in FREE_KINDS
        if free:
            return Cost(name, "орієнтовно", Decimal(0), currency, "Вхід: зазвичай безкоштовно.", "tickets")
        return Cost(name, "невідомо", None, None, "Вхід: ціну не знайдено.", "tickets")
    amount = convert(Decimal(typical), "EUR", currency)
    if amount is None:
        return Cost(name, "невідомо", None, None, "Вхід: ціну не знайдено.", "tickets")
    total = tidy(amount * units)
    basis = "платний вхід, суму оцінено за типом місця" if fee else "оцінка за типом місця"
    return Cost(name, "орієнтовно", total, currency, f"Вхід: орієнтовно {total} {currency} для групи ({basis}).", "tickets")


def daily_costs(trip, days):
    """Орієнтовні витрати на харчування й місцевий транспорт на всю групу за кількість днів у місті."""
    names = ("Харчування", "Місцевий транспорт")
    unknown = [Cost(name, "невідомо", None, None, "Суму не оцінено для цієї валюти.", group)
               for name, group in zip(names, ("food", "local"))]
    if days < 1 or trip["currency"] not in APPROX_PER_EUR:
        return unknown
    children = Decimal(len(trip["child_ages"]))
    meals = Decimal(trip["adults"]) + children * CHILD_SHARE
    rides = group_units(trip)
    result = []
    for name, rate, units, note, group in (
            ("Харчування", FOOD_EUR, meals, "середній рівень цін європейського міста, діти — половина", "food"),
            ("Місцевий транспорт", LOCAL_TRANSPORT_EUR, rides,
             "проїзний або кілька поїздок на день, діти до 6 років безкоштовно", "local")):
        total = tidy(convert(Decimal(rate), "EUR", trip["currency"]) * units * days)
        result.append(Cost(name, "орієнтовно", total, trip["currency"],
                           f"Орієнтовно за {days} дн.: {note}. Фактичні витрати залежать від ваших звичок.", group))
    return result
