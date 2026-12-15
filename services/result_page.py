"""Дані для сторінки результату: обкладинка, дні з блоками розкладу, карта й розподіл бюджету."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from services.place_quality import TYPES
from services.tourism_http import web_url
from services.wikidata_service import COMMONS_THUMB_HOSTS, https_image_url
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES


WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")
GROUPS = (
    ("transport", "Транспорт до міста"), ("lodging", "Житло"), ("tickets", "Вхідні квитки"),
    ("food", "Харчування"), ("local", "Місцевий транспорт"), ("other", "Інше"), ("reserve", "Резерв"),
)
GROUP_LABELS = dict(GROUPS)
STATE_LABELS = {"відомо": "підтверджено", "орієнтовно": "орієнтовно", "невідомо": "невідомо"}
# Кольори сегментів діаграми беруться з пастельної палітри Priamui.
GROUP_COLORS = {"transport": "#C5AEF5", "lodging": "#F5B6D7", "tickets": "#FFE59E", "food": "#F7C59F",
                "local": "#A8D8D0", "other": "#D9D2E0", "reserve": "#C9C0D6", "left": "#EEE8F2"}


def plural(value, one, few, many):
    if value % 10 == 1 and value % 100 != 11:
        return f"{value} {one}"
    if 2 <= value % 10 <= 4 and not 12 <= value % 100 <= 14:
        return f"{value} {few}"
    return f"{value} {many}"


def duration_text(minutes):
    hours, rest = divmod(int(minutes), 60)
    if hours and rest:
        return f"{hours} год {rest} хв"
    return f"{hours} год" if hours else f"{rest} хв"


def money(value, currency):
    if value is None:
        return None
    text = f"{Decimal(value):,.0f}".replace(",", " ")
    return f"{text} {currency}"


def safe_link(value):
    return web_url(value)


def price_label(visit, meta, currency):
    """Підпис вартості для групи. Непідтверджені дані не видаємо за відомі, а відсутню ціну не вважаємо нульовою."""
    value = visit["estimated_cost"]
    if value is None:
        return {"text": "Ціну не підтверджено", "state": "unknown", "hint": ""}
    state = meta.get("state") if meta else None
    if value == 0:
        text = "Безкоштовно" if state == "відомо" else "Зазвичай безкоштовно"
        return {"text": text, "state": "free", "hint": ""}
    exact = state == "відомо"
    return {"text": ("" if exact else "≈ ") + money(value, currency) + " для групи",
            "state": "known" if exact else "estimate", "hint": "" if exact else "орієнтовно"}


def category_label(visit):
    label = TYPES.get(visit.get("tourist_type"), ("",))[0] if visit.get("tourist_type") != "other" else ""
    label = label or (visit["category_names"][0] if visit.get("category_names") else "")
    return label[:1].upper() + label[1:]


def minutes_of(value):
    return value.hour * 60 + value.minute


def clock(minutes):
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build_day(number, date, visits, meta, days_meta, hotel_name, currency):
    """Картки пам'яток і проміжні блоки (дорога, обід, відпочинок, повернення) одного дня."""
    blocks, cards = [], []
    lunch_meta = (days_meta.get(str(number)) or {})
    lunch_window = lunch_meta.get("lunch")
    lunch_done = False
    for index, visit in enumerate(visits, 1):
        info = meta.get(str(visit["place_id"]))
        start = minutes_of(visit["visit_time"]) if visit["visit_time"] else None
        lunch = info["lunch"] if info else 0
        rest = info["rest"] if info else 0
        net = max(1, (visit["duration_minutes"] or 0) - lunch - rest) if visit["duration_minutes"] else None
        if info and info["transfer"]:
            origin = ("попереднього місця" if index > 1 else
                      "житла" if info["origin"] == "hotel" else "центру міста")
            blocks.append({"type": "move", "text": f"Дорога від {origin}", "minutes": info["transfer"],
                           "icon": "footprints" if info["transfer"] <= 20 else "bus"})
        if lunch_window and not lunch_done and not lunch and start is not None:
            window_start = int(lunch_window[0][:2]) * 60 + int(lunch_window[0][3:])
            if start >= window_start and not any(b["type"] == "lunch" for b in blocks):
                blocks.append(lunch_block(lunch_window, lunch_meta))
                lunch_done = True
        card = {
            "n": index, "place_id": visit["place_id"], "name": visit["name"], "category": category_label(visit),
            "start": clock(start) if start is not None else None,
            "end": clock(start + net) if start is not None and net else None,
            "duration": duration_text(net) if net else None,
            "price": price_label(visit, info, currency),
            "description": visit.get("description"), "description_url": visit.get("description_url"),
            "image": https_image_url(visit.get("image_url"), COMMONS_THUMB_HOSTS)
            if visit.get("image_license") and visit.get("image_attribution") else None,
            "image_license": visit.get("image_license"), "image_attribution": visit.get("image_attribution"),
            "website": safe_link(visit.get("website_url")), "booking": safe_link(visit.get("booking_url")),
            "latitude": visit.get("latitude"), "longitude": visit.get("longitude"),
            "flags": [], "hint": visit.get("price"),
        }
        if info and not info["verified"]:
            card["flags"].append("Години роботи потребують уточнення")
        if info and info["holiday"]:
            card["flags"].append("У святковий день роботу не підтверджено")
        if not info and visit.get("notes"):
            card["flags"].append(visit["notes"])
        cards.append(card)
        blocks.append({"type": "visit", "card": card})
        cursor = start + net if start is not None and net else None
        if lunch and cursor is not None:
            blocks.append(lunch_block([clock(cursor), clock(cursor + lunch)], lunch_meta, minutes=lunch))
            lunch_done = True
            cursor += lunch
        if rest and cursor is not None:
            blocks.append({"type": "rest", "text": "Відпочинок", "minutes": rest, "start": clock(cursor)})
            cursor += rest
        if info and info["back"] and cursor is not None:
            blocks.append({"type": "return", "text": "Повернення до міста", "minutes": info["back"],
                           "start": clock(cursor), "arrive": clock(cursor + info["back"])})
    if lunch_window and not lunch_done and visits:
        blocks.append(lunch_block(lunch_window, lunch_meta))
    return {"number": number, "date": date, "weekday": WEEKDAYS[date.weekday()], "cards": cards, "blocks": blocks}


def lunch_block(window, lunch_meta, minutes=None):
    first, last = window
    spent = minutes or (int(last[:2]) * 60 + int(last[3:])) - (int(first[:2]) * 60 + int(first[3:]))
    return {"type": "lunch", "text": "Обід", "minutes": spent, "start": first, "end": last,
            "place": lunch_meta.get("meal")}


def budget_chart(result, visit_names):
    """Суми за групами, розподіл за станом даних і залишок бюджету."""
    currency = result["currency"]
    groups = {key: Decimal(0) for key, _ in GROUPS}
    states = {"відомо": Decimal(0), "орієнтовно": Decimal(0)}
    unknown = []
    rows = []
    for cost in result["costs"]:
        group = cost.get("group") or legacy_group(cost["label"], visit_names)
        value = Decimal(cost["value"]) if cost["value"] is not None and cost["currency"] == currency else None
        row = {"label": cost["label"], "group": group, "state": cost["state"],
               "state_label": STATE_LABELS.get(cost["state"], cost["state"]),
               "value": value, "text": money(value, currency) if value is not None else None,
               "free": value == 0 and group == "tickets",
               "note": "" if (cost.get("note") or "").startswith("Вхід:") else cost.get("note", "")}
        if value is None:
            unknown.append(row)
        else:
            groups[group] += value
            states[cost["state"]] = states.get(cost["state"], Decimal(0)) + value
        rows.append(row)
    return groups, states, unknown, rows


def legacy_group(label, visit_names):
    """Для старих результатів, де група витрат ще не зберігалась."""
    if label == "Житло":
        return "lodging"
    if label.startswith("Транспорт туди") or label.startswith("Транспорт назад"):
        return "transport"
    if label.startswith("Харчування"):
        return "food"
    if label.startswith("Місцевий транспорт"):
        return "local"
    return "tickets" if label in visit_names else "other"


def build_budget(trip, result, visit_names):
    currency = result["currency"] or trip["currency"]
    groups, states, unknown, rows = budget_chart({**result, "currency": currency}, visit_names)
    reserve = Decimal(result.get("reserve") or 0)
    groups["reserve"] = reserve
    budget = Decimal(trip["budget"])
    spent = sum(groups.values(), Decimal(0))
    left = budget - spent
    scale = max(budget, spent)
    segments, offset = [], Decimal(0)
    for key, label in GROUPS:
        if groups[key] > 0:
            share = groups[key] / scale * 100
            segments.append({"key": key, "label": label, "value": groups[key], "text": money(groups[key], currency),
                             "color": GROUP_COLORS[key], "start": float(offset), "end": float(offset + share),
                             "percent": round(float(share))})
            offset += share
    if left > 0:
        share = left / scale * 100
        segments.append({"key": "left", "label": "Залишок бюджету", "value": left, "text": money(left, currency),
                         "color": GROUP_COLORS["left"], "start": float(offset), "end": float(offset + share),
                         "percent": round(float(share))})
    stops = ", ".join(f"{s['color']} {s['start']:.2f}% {s['end']:.2f}%" for s in segments) or "#EEE8F2 0% 100%"
    return {
        "currency": currency, "budget": money(budget, currency), "spent": money(spent - reserve, currency),
        "left": money(left, currency), "over": left < 0, "reserve": money(reserve, currency) if reserve else None,
        "known": money(states.get("відомо", 0), currency), "estimated": money(states.get("орієнтовно", 0), currency),
        "segments": segments, "gradient": f"conic-gradient({stops})", "unknown": unknown, "rows": rows,
        "has_unknown": bool(unknown),
        "percent_used": min(100, round(float((spent / budget) * 100))) if budget else 0,
    }


def travelers_text(trip):
    parts = [plural(int(trip["adults"]), "дорослий", "дорослих", "дорослих")]
    if trip["child_ages"]:
        parts.append(plural(len(trip["child_ages"]), "дитина", "дитини", "дітей"))
    return ", ".join(parts)


def build_page(trip, dates, result):
    """Збирає все, що потрібно шаблону. Розклад береться з recommendations (visits/days), якщо він збережений."""
    recommendations = result.get("recommendations") or {}
    meta, days_meta = recommendations.get("visits") or {}, recommendations.get("days") or {}
    currency = result.get("currency") or trip["currency"]
    preferences = trip.get("preferences") or {}
    hotel_name = result.get("hotel")
    by_day = {}
    for visit in result.get("visits", ()):
        by_day.setdefault(visit["day_number"], []).append(visit)
    days = [build_day(number, date, by_day.get(number, []), meta, days_meta, hotel_name, currency)
            for number, date in enumerate(dates, 1)]
    names = {visit["name"] for visit in result.get("visits", ())}
    cover = recommendations.get("cover") or {}
    cover_url = https_image_url(cover.get("image_url"), COMMONS_THUMB_HOSTS) if cover else None
    if cover_url:
        cover_credit = f"{cover.get('image_license', '')} · {cover.get('image_attribution', '')}".strip(" ·")
    else:
        # Запасний варіант: фото першого за порядком місця, яке має підтверджену ліцензію.
        first = next((card for day in days for card in day["cards"] if card["image"]), None)
        cover_url = first["image"] if first else None
        cover_credit = (f"{first['name']} · {first['image_license']} · {first['image_attribution']}") if first else ""
    pace = TRAVEL_PACES.get(preferences.get("travel_pace") or DEFAULT_TRAVEL_PACE)
    tabs = [("route", "Маршрут", "map-pin")]
    if preferences.get("need_accommodation"):
        tabs.append(("lodging", "Житло", "bed-double"))
    if preferences.get("need_flight") or preferences.get("need_train") or preferences.get("need_bus"):
        tabs.append(("tickets", "Квитки", "plane"))
    tabs.append(("costs", "Витрати", "luggage"))
    markers = {day["number"]: [{"n": card["n"], "id": card["place_id"], "name": card["name"],
                                "lat": card["latitude"], "lon": card["longitude"], "time": card["start"],
                                "category": card["category"], "price": card["price"]["text"],
                                "image": card["image"], "website": card["website"]}
                               for card in day["cards"] if card["latitude"] is not None and card["longitude"] is not None]
               for day in days}
    hotel_point = None
    if result.get("hotel_latitude") is not None and result.get("hotel_longitude") is not None:
        hotel_point = {"name": result["hotel"], "lat": result["hotel_latitude"], "lon": result["hotel_longitude"]}
    return {
        "days": days, "tabs": tabs, "cover_url": cover_url, "cover_credit": cover_credit,
        "dates_text": f"{trip['start_date']:%d.%m.%Y} — {trip['end_date']:%d.%m.%Y}",
        "length_text": plural(trip["days"], "день", "дні", "днів"),
        "travelers": travelers_text(trip), "pace": pace,
        "interests": trip.get("category_names") or [],
        "budget": build_budget(trip, {**result, "currency": currency}, names),
        "map": {"days": markers, "hotel": hotel_point},
        "has_visits": any(day["cards"] for day in days),
        "hotel_link": safe_link(result.get("hotel_booking_url") or result.get("hotel_website_url")
                                or result.get("hotel_property_url")),
        "transport": transport_cards(result, recommendations, currency),
    }


def local_time(value):
    """Дата й час відправлення чи прибуття у вигляді «10.01.2027 23:00» (час за місцем події, без пояса)."""
    try:
        return f"{datetime.fromisoformat(value):%d.%m.%Y %H:%M}"
    except (TypeError, ValueError):
        return (value or "").replace("T", " ")


def transport_cards(result, recommendations, currency):
    cards = []
    modes = {"bus": "Автобус", "flight": "Літак", "train": "Потяг"}
    for key, label in (("outbound", "Туди"), ("return", "Назад")):
        choice = recommendations.get(key)
        mode = result.get(f"{key}_mode")
        if not choice or not mode:
            cards.append({"label": label, "missing": True})
            continue
        price = result.get(f"{key}_price")
        basis = result.get(f"{key}_basis")
        cards.append({
            "label": label, "missing": False, "mode": modes.get(mode, mode), "mode_code": mode,
            "operator": result.get(f"{key}_operator") or "Перевізник невідомий",
            "departure": local_time(choice.get("departure")), "arrival": local_time(choice.get("arrival")),
            "from": result.get(f"{key}_from"), "to": result.get(f"{key}_to"),
            "duration": duration_text(result[f"{key}_minutes"]) if result.get(f"{key}_minutes") else None,
            "stops": result.get(f"{key}_stops"), "travel_class": result.get(f"{key}_class"),
            "price": (money(price, result.get(f"{key}_currency") or currency)
                      + (" за пасажира" if basis == "per_passenger" else " за групу" if basis == "group" else ""))
            if price is not None else "Ціну не підтверджено",
            "manual": choice.get("manual"), "conditional": choice.get("conditional"),
            "link": safe_link(result.get(f"{key}_booking_url") or result.get(f"{key}_search_url")),
        })
    return cards
