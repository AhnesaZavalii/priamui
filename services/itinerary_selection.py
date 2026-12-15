"""Вибір збережених пропозицій та облік витрат групи."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from math import ceil, log10
from types import SimpleNamespace

from services.carrier_pet_rules import pet_compatibility
from services.flight_service import instant, zone
from services.overpass_service import valid_coordinates
from services.place_service import distance_metres


@dataclass(frozen=True)
class Cost:
    label: str
    state: str
    value: Decimal | None = None
    currency: str | None = None
    note: str = ""
    # Група для діаграми бюджету: transport, lodging, tickets, food, local, other.
    group: str = "other"


def proximity(first, second):
    points = [SimpleNamespace(latitude=row.get("latitude"), longitude=row.get("longitude"))
              for row in (first, second)]
    if all(valid_coordinates(p.latitude, p.longitude) for p in points):
        return distance_metres(*points) / 1000
    return None


def transport_cost(offer, label, trip):
    if not offer or offer["price"] is None:
        return Cost(label, "невідомо", group="transport")
    basis = offer.get("price_basis")
    amount = offer["price"]
    if basis == "per_passenger":
        amount *= trip["adults"] + len(trip["child_ages"])
    state = "відомо" if basis in ("group", "per_passenger") else "орієнтовно"
    note = "основа ціни невідома" if state == "орієнтовно" else "сума за групу за даними пропозиції"
    return Cost(label, state, amount, offer["currency"], note, "transport")


def hotel_cost(offer):
    if not offer or offer["total_price"] is None:
        return Cost("Житло", "невідомо", group="lodging")
    taxes = {"after_tax": "із податками", "before_tax": "до податків", "unspecified": "податки не уточнено"}
    return Cost("Житло", "орієнтовно", offer["total_price"], offer["currency"],
                f"{taxes.get(offer.get('total_price_tax_status'), 'податки не уточнено')}, сума за всі кімнати не підтверджена",
                "lodging")


def price_penalty(cost, trip):
    if cost.value is None or cost.currency != trip["currency"]:
        return 2
    ratio = min(Decimal(10), cost.value / trip["budget"])
    return float(ratio) * (14 if cost.state == "відомо" else 8)


def local_time(offer, field):
    location_zone = zone(offer.get(field + "_timezone"))
    value = offer[field + "_time"]
    if location_zone and value.tzinfo is not None:
        return value.astimezone(location_zone)
    return None


@dataclass(frozen=True)
class DepartureMargin:
    transfer: int
    terminal: int
    baggage: int
    family: int
    checkout: int

    @property
    def total(self):
        return self.transfer + self.terminal + self.baggage + self.family + self.checkout


def departure_margin(trip, offer, origin=None):
    """Оціночний переїзд до термінала та окремий запас на решту етапів."""
    flight = offer["transport_type"] == "flight"
    station = {"latitude": offer.get("departure_latitude"), "longitude": offer.get("departure_longitude")}
    distance = proximity(origin or trip, station)
    if flight:
        transfer = 75 if distance is None else max(60, 25 + ceil(distance * 60 / 25))
    else:
        transfer = 35 if distance is None else max(35, 15 + ceil(distance * 60 / 18))
    return DepartureMargin(transfer, 120 if flight else 25, 15 if flight else 0,
                           (20 if flight else 10) if trip["child_ages"] else 0,
                           30 if trip["need_accommodation"] else 0)


def hotel_candidates(trip, offers, check_in, check_out):
    candidates = []
    if not trip["need_accommodation"] or check_in is None or check_out is None or check_in >= check_out:
        return candidates
    for offer in offers:
        if (offer["check_in"], offer["check_out"]) != (check_in, check_out):
            continue
        amenities = {name.lower().replace("-", " ") for name in offer.get("amenities") or ()}
        if ((trip["has_pets"] and (offer.get("pet_friendly") is False or amenities & {"no pets", "pets not allowed"}))
                or (trip["child_ages"] and amenities & {"adults only", "no children", "not child friendly"})):
            continue
        distance = proximity(offer, trip)
        cost = hotel_cost(offer)
        scores = {
            "рейтинг": float(offer.get("rating") or 0),
            "відгуки": log10(1 + (offer.get("reviews_count") or 0)) / 2,
            "розташування": 2 / (1 + distance) if distance is not None else 0,
            "тварини": 3 if trip["has_pets"] and offer.get("pet_friendly") is True else 0,
            "умови для сім’ї": 2 if trip["child_ages"] and amenities & {"kid friendly", "child friendly", "family friendly"} else 0,
            "ціна": -price_penalty(cost, trip),
        }
        candidates.append({**offer, "cost": cost, "score": sum(scores.values()), "score_details": scores})
    return sorted(candidates, key=lambda row: (not row["is_selected"], -row["score"], row["id"]))


def combination_budget(trip, costs, reserve):
    amounts = [item for item in costs if item.value is not None and item.currency == trip["currency"]]
    known = sum((item.value for item in amounts if item.state == "відомо"), Decimal(0))
    return known + reserve > trip["budget"], sum((item.value for item in amounts), reserve) > trip["budget"]


def transport_choice(trip, offers, warnings, *, hotels=(), reserve=Decimal(0)):
    if not trip["modes"]:
        return None, None, {}, None
    eligible = {"outbound": [], "return": []}
    group_size = trip["adults"] + len(trip["child_ages"])
    pet_exclusions = {}
    for offer in offers:
        direction = offer["direction"]
        if direction not in eligible or offer["transport_type"] not in trip["modes"]:
            continue
        cities = (trip["departure_city_id"], trip["city_id"])
        expected = cities if direction == "outbound" else cities[::-1]
        if (offer["departure_city_id"], offer["arrival_city_id"]) != expected:
            continue
        details = offer.get("provider_details") or {}
        if (details.get("empty_search_at") or details.get("bookable") is False
                or str(details.get("status") or "").lower().replace("_", "").replace(" ", "")
                in {"cancelled", "canceled", "unavailable", "notavailable", "soldout"}
                or (offer.get("tickets_left") is not None and offer["tickets_left"] < group_size)):
            continue
        depart, arrive = (local_time(offer, field) for field in ("departure", "arrival"))
        date = trip["start_date"] if direction == "outbound" else trip["end_date"]
        if not depart or not arrive or depart.date() != date or instant(arrive) <= instant(depart):
            continue
        if direction == "outbound" and arrive.date() > trip["end_date"]:
            continue
        pet_status, rules = pet_compatibility(offer) if trip["has_pets"] else ("irrelevant", ())
        if pet_status == "excluded":
            label = ", ".join(rule.carrier for rule in rules) or "явна заборона в пропозиції"
            pet_exclusions[label] = pet_exclusions.get(label, 0) + 1
            continue
        margin = departure_margin(trip, offer) if direction == "return" else None
        buffer = margin.total if margin else 120 if offer["transport_type"] == "flight" else 60
        quiet_time = arrive if direction == "outbound" else depart
        cost = transport_cost(offer, "", trip)
        family = bool(trip["child_ages"])
        scores = {
            "ціна": price_penalty(cost, trip),
            "тривалість": offer["duration_minutes"] / (100 if family else 150),
            "пересадки": offer["stops"] * (3 if family else 1.5),
            "час": (3 if family else 1) * (quiet_time.hour < 7 or quiet_time.hour >= 22)
                   + (quiet_time.hour / 8 if direction == "outbound" else (24 - quiet_time.hour) / 8),
            "тварини": 2 if pet_status == "conditional" else 0,
        }
        eligible[direction].append({**offer, "departure_local": depart, "arrival_local": arrive,
                                    "buffer": buffer, "margin": margin, "score": sum(scores.values()),
                                    "score_details": scores, "cost": cost, "pet_status": pet_status})
    choices = {direction: sorted(rows, key=lambda row: (row["pet_status"] == "conditional", row["score"], row["id"]))
               for direction, rows in eligible.items()}
    alternatives = {direction: [row for row in rows if row["pet_status"] != "conditional"][:3]
                                + [row for row in rows if row["pet_status"] == "conditional"][:3]
                    for direction, rows in choices.items()}
    if pet_exclusions:
        warnings.append("Відхилено перевезення тварини: " + ", ".join(
            f"{carrier} ({amount})" for carrier, amount in sorted(pet_exclusions.items())
        ) + ".")
    best = None
    by_dates = {}
    has_reported_pair = False
    for there in choices["outbound"]:
        for back in choices["return"]:
            check_in, check_out = there["arrival_local"].date(), back["departure_local"].date()
            needs_room = trip["need_accommodation"] and check_in < check_out
            gap = instant(back["departure_local"]) - instant(there["arrival_local"])
            if gap <= timedelta(minutes=there["buffer"] + back["buffer"] + (45 if needs_room else 0)):
                continue
            dates = (check_in, check_out)
            if dates not in by_dates:
                by_dates[dates] = hotel_candidates(trip, hotels, *dates)
            conditional = sum(row["pet_status"] == "conditional" for row in (there, back))
            has_reported_pair |= conditional == 0
            for hotel in by_dates[dates] or [None]:
                costs = [there["cost"], back["cost"]]
                if needs_room:
                    costs.append(hotel_cost(hotel))
                known_over, estimate_over = combination_budget(trip, costs, reserve)
                manual_transport = int(there["is_selected"]) + int(back["is_selected"])
                manual_hotel = bool(hotel and hotel["is_selected"])
                rank = (-manual_transport, not manual_hotel, conditional, needs_room and hotel is None,
                        known_over, estimate_over,
                        there["score"] + back["score"] - (hotel["score"] if hotel else 0),
                        there["id"], back["id"], hotel["id"] if hotel else 0)
                if best is None or rank < best[0]:
                    best = (rank, there, back, hotel)
    if best is None:
        warnings.append("Немає сумісної пари транспорту. Перевірте альтернативи або оновіть пропозиції.")
        if trip["has_pets"]:
            warnings.append("Підтверджено сумісної пари для подорожі з твариною не знайдено.")
        return None, None, alternatives, None
    _, there, back, hotel = best
    selected = {row["id"] for row in (there, back) if row["is_selected"]}
    if any(row["is_selected"] and row["id"] not in selected for row in offers):
        warnings.append("Частина ручних транспортних виборів не увійшла до сумісної пари.")
    warnings.append("Наявність і тарифи збережених транспортних пропозицій потребують повторного підтвердження.")
    if trip["has_pets"]:
        if not has_reported_pair:
            warnings.append("Підтверджено сумісної пари для подорожі з твариною не знайдено.")
        if any(row["pet_status"] == "conditional" for row in (there, back)):
            warnings.append("Транспорт умовний. Уточніть правила перевезення тварин до бронювання.")
        else:
            warnings.append("Сумісність із твариною позначено в пропозиції. Підтвердьте умови в кожного перевізника.")
    return there, back, alternatives, hotel


def accommodation_choice(trip, offers, check_in, check_out, warnings, *, selected=None, reserve=Decimal(0)):
    if not trip["need_accommodation"]:
        return None, []
    if check_in is None or check_out is None:
        warnings.append("Спершу визначте час прибуття й відправлення для пошуку житла.")
        return None, []
    if check_in >= check_out:
        warnings.append("За фактичними датами перебування ночівлі немає.")
        return None, []
    candidates = hotel_candidates(trip, offers, check_in, check_out)
    if not candidates:
        warnings.append(f"Потрібен новий пошук житла на {check_in} — {check_out}.")
        return None, []
    chosen = selected or min(candidates, key=lambda row: (
        not row["is_selected"], *combination_budget(trip, [row["cost"]], reserve), -row["score"], row["id"],
    ))
    warnings.append(f"Підтвердьте доступність {trip['rooms_count']} кімнат, податки та остаточну ціну за групу.")
    if trip["has_pets"] and chosen.get("pet_friendly") is None:
        warnings.append("Житло умовне. Підтвердьте можливість проживання з твариною.")
    return chosen, [row for row in candidates if row["id"] != chosen["id"]][:3]


def budget_summary(trip, costs, reserve, warnings):
    totals = {state: Decimal(0) for state in ("відомо", "орієнтовно", "резерв")}
    for cost in costs:
        if cost.value is not None and cost.currency == trip["currency"]:
            totals[cost.state] += cost.value
    totals["резерв"] = reserve
    unresolved = [cost for cost in costs if cost.value is None or cost.currency != trip["currency"]]
    remaining = trip["budget"] - sum(totals.values())
    if totals["відомо"] > trip["budget"]:
        warnings.append("Підтверджені суми перевищують бюджет. Перегляньте транспорт, житло або платні відвідування.")
    elif remaining < 0:
        warnings.append("Орієнтир витрат перевищує бюджет. Перегляньте альтернативи й відвідування з відомою нижчою ціною.")
    if unresolved or any(c.state == "орієнтовно" for c in costs):
        warnings.append("Відповідність загальному бюджету не підтверджено. Суми в інших валютах не конвертовано.")
    return totals, remaining, unresolved
