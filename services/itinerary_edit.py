"""Ручні зміни маршруту: видалення й заміна пам'ятки з перерахунком розкладу та витрат."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from services.itinerary_schedule import make_candidates
from services.itinerary_selection import proximity
from services.itinerary_service import generate


MAX_SUGGESTIONS = 6
# Спершу відбираємо за близькістю й інтересами, а лише потім перевіряємо години й бюджет повним розкладом.
PREFILTER = 14


class EditError(ValueError):
    """Зміну не можна виконати. Текст призначений для користувача."""


def layout_from_rows(start_date, rows):
    """Розклад днів за збереженими відвідуваннями: {дата: [id місць у порядку відвідування]}."""
    layout = {}
    for row in sorted(rows, key=lambda item: (item["day_number"], item["visit_order"])):
        layout.setdefault(start_date + timedelta(days=row["day_number"] - 1), []).append(row["place_id"])
    return layout


def find_place(layout, place_id):
    for date, ids in layout.items():
        if place_id in ids:
            return date, ids.index(place_id)
    raise EditError("Цього місця немає в маршруті. Оновіть сторінку.")


def changed(layout, place_id, replacement=None):
    date, index = find_place(layout, place_id)
    result = {day: list(ids) for day, ids in layout.items()}
    if replacement is None:
        del result[date][index]
    else:
        result[date][index] = replacement
    return result


def suggestions(snapshot, layout, place_id):
    """Рекомендовані заміни: інтереси, відстань до замінюваного місця, бюджет і години роботи вже перевірені розкладом."""
    date, _ = find_place(layout, place_id)
    trip, places = snapshot["trip"], snapshot["places"]
    removed = next((place for place in places if place["id"] == place_id), None)
    if removed is None:
        raise EditError("Місце не знайдено.")
    base = generate(snapshot, layout=layout)
    candidates, _, _ = make_candidates(trip, places)
    used = {identifier for ids in layout.values() for identifier in ids}
    excursion = candidates.get(place_id) is not None and candidates[place_id].excursion
    ranked = []
    for candidate in candidates.values():
        if candidate.place["id"] in used or (candidate.excursion and not excursion):
            continue
        distance = proximity(removed, candidate.place)
        if distance is None:
            continue
        ranked.append((-(candidate.rating.total - 2.5 * min(distance, 8)), candidate.place["id"], candidate))
    ranked.sort(key=lambda item: item[:2])
    result = []
    for _, identifier, candidate in ranked[:PREFILTER]:
        plan = generate(snapshot, layout=changed(layout, place_id, identifier))
        visit = next((v for v in plan.visits if v.place["id"] == identifier and v.date == date), None)
        if visit is None or not (plan.remaining >= 0 or plan.remaining >= base.remaining):
            continue
        result.append({"id": identifier, "name": candidate.place["name"], "kind": candidate.kind,
                       "start": visit.start.strftime("%H:%M"), "price": visit.cost.value,
                       "state": visit.cost.state, "distance_km": round(proximity(removed, candidate.place), 1)})
        if len(result) == MAX_SUGGESTIONS:
            break
    return result


def apply_edit(snapshot, layout, action, place_id, replacement=None):
    """Новий розклад після видалення або заміни. Повертає (план, новий розклад)."""
    if action == "remove":
        new_layout = changed(layout, place_id)
    elif action == "replace":
        allowed = {item["id"] for item in suggestions(snapshot, layout, place_id)}
        if replacement not in allowed:
            raise EditError("Це місце більше не підходить для заміни. Виберіть інше.")
        new_layout = changed(layout, place_id, replacement)
    else:
        raise EditError("Невідома дія.")
    plan = generate(snapshot, layout=new_layout)
    placed = {visit.place["id"] for visit in plan.visits}
    if action == "replace" and replacement not in placed:
        raise EditError("Нове місце не вдалося вмістити в розклад.")
    return plan, new_layout
