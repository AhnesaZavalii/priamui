"""Детермінований розклад відвідувань за локальним часом міста."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import ceil, log10
import re

from services.itinerary_selection import Cost, proximity
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES, TravelPace


WEEK = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
NIGHTLIFE = 11
CLAUSE = re.compile(
    r"(?:(?P<days>[A-Za-z,-]+)\s+)?(?P<hours>off|closed|\d\d:\d\d-\d\d:\d\d"
    r"(?:\s*,\s*\d\d:\d\d-\d\d:\d\d)*)"
)


@dataclass(frozen=True)
class Visit:
    day: int
    order: int
    date: date
    place: dict
    start: time
    duration: int
    distance_km: float
    transfer_minutes: int
    break_minutes: int
    cost: Cost
    notes: tuple[str, ...]
    kind: str
    rating: Rating


def minute(value):
    hours, minutes = map(int, value.split(":"))
    if not (minutes < 60 and (hours < 24 or (hours == 24 and minutes == 0))):
        raise ValueError
    return hours * 60 + minutes


def weekdays(text):
    if not text:
        return set(range(7))
    days = set()
    for part in text.split(","):
        first, separator, last = part.partition("-")
        start = WEEK.index(first)
        end = WEEK.index(last) if separator else start
        days.update((start + offset) % 7 for offset in range((end - start) % 7 + 1))
    return days


def hours_for_day(value, weekday):
    if value and value.strip() == "24/7":
        return [(0, 1440)], True
    windows = []
    unknown = not value
    closed = False
    for clause in (value or "").split(";"):
        matched = CLAUSE.fullmatch(clause.strip())
        if not matched:
            unknown = True
            continue
        try:
            days = weekdays(matched["days"])
            if matched["hours"] in ("off", "closed"):
                closed |= weekday in days
                continue
            periods = [tuple(map(minute, item.strip().split("-"))) for item in matched["hours"].split(",")]
            if any(start == end or start == 1440 for start, end in periods):
                raise ValueError
            for start, end in periods:
                if weekday in days:
                    windows.append((start, end if start < end else 1440))
                if start > end > 0 and (weekday - 1) % 7 in days:
                    windows.append((0, end))
        except ValueError:
            unknown = True
    if closed:
        return [], True
    if not windows and unknown:
        return [(0, 1440)], False
    return sorted(windows), not unknown


def venue_cost(place, currency):
    price = place.get("estimated_price")
    if price is not None:
        return Cost(place["name"], "орієнтовно", price, place.get("currency"),
                    "оцінка з довідника, основа ціни для групи невідома")
    if str(place.get("fee") or "").strip().lower() == "no":
        return Cost(place["name"], "відомо", Decimal(0), currency, "позначено безкоштовний вхід")
    return Cost(place["name"], "невідомо")


# Тип, доказовість і тривалість задаються окремо від широких категорій провайдера.
TYPES = {
    "landmark": ("пам’ятка", 5.0, 75, 55),
    "museum": ("музей", 5.0, 105, 80),
    "park": ("парк", 3.2, 65, 50),
    "restaurant": ("заклад харчування", 0.0, 60, 60),
    "viewpoint": ("оглядовий майданчик", 4.0, 45, 35),
    "amusement": ("парк розваг", 4.0, 180, 140),
    "cinema": ("кінотеатр", 0.0, 35, 30),
    "performance": ("театр або концертний зал", 0.0, 45, 35),
    "shop": ("магазин або ринок", 0.3, 40, 35),
    "nightlife": ("нічне життя", 2.0, 60, 60),
    "other": ("інше", 1.0, 50, 45),
}
TYPE_HINTS = {
    "museum": r"\b(?:museum|musée|museo|музей|музеї|gallery|galerie|галерея)\b",
    "amusement": r"\b(?:amusement park|theme park|parc d[’']attractions|парк атракціонів|парк розваг)\b",
    "cinema": r"\b(?:cinéma|cinema|cinémathèque|movie theat(?:er|re)|multiplex|кінотеатр|cineplex|mk2)\b",
    "performance": r"\b(?:concert hall|salle de concert|concert venue|théâtre|theatre|opera house|"
                   r"концертна зала|концертний зал|театр|театрі)\b",
    "restaurant": r"\b(?:restaurant|café|bistro|brasserie|кафе|ресторан|кав’ярня|піцерія)\b",
    "shop": r"\b(?:souvenirs?|gift shop|shopping mall|department store|сувеніри|магазин)\b",
    "viewpoint": r"\b(?:viewpoint|observation deck|оглядовий майданчик)\b",
    "park": r"\b(?:park|parc|jardin|garden|парк|сад)\b",
    "landmark": r"\b(?:monument|landmark|palace|palais|cathedral|cathédrale|basilica|"
                r"палац|собор|вежа|tower|tour|арка)\b",
}
# Номери відповідають категоріям у database/seed.sql. Кожне місце займає одну категорію різноманітності.
TYPE_CATEGORIES = {"museum": 3, "amusement": 6, "cinema": 6, "performance": 3,
                   "restaurant": 5, "shop": 7, "viewpoint": 9, "park": 4, "nightlife": NIGHTLIFE}
EVENT_TYPES = {"cinema", "performance"}
EVENING_TYPES = {"park", "restaurant", "viewpoint", "amusement", "nightlife"}


@dataclass(frozen=True)
class PaceProfile:
    start: time
    pause: int
    family_pause: int
    lunch: int
    family_lunch: int
    effort: int


PACE_PROFILES = {
    "relaxed": PaceProfile(time(10), 25, 30, 90, 90, 280),
    "balanced": PaceProfile(time(9), 15, 20, 60, 60, 440),
    "active": PaceProfile(time(8), 10, 15, 45, 60, 540),
}


@dataclass(frozen=True)
class DailyPace:
    option: TravelPace
    opening: time
    closing_hour: int
    youngest: int | None
    minimum: int
    maximum: int
    effort: int
    pause: int
    lunch: int
    speed: float


@dataclass(frozen=True)
class Rating:
    interests: float
    popularity: float
    significance: float
    category: float = 0
    distance: float = 0
    constraints: float = 0

    @property
    def total(self):
        return sum((self.interests, self.popularity, self.significance, self.category, self.distance, self.constraints))


@dataclass(frozen=True)
class Candidate:
    place: dict
    kind: str
    category: int
    duration: int
    cost: Cost
    rating: Rating


@dataclass(frozen=True)
class Day:
    date: date
    number: int
    opening: datetime
    closing: datetime
    lunch: tuple[datetime, datetime] | None = None


@dataclass(frozen=True)
class Slot:
    candidate: Candidate
    start: datetime
    end: datetime
    distance: float
    movement: int
    pause: int
    hours_verified: bool
    wait: float


@dataclass(frozen=True)
class DaySummary:
    day: Day
    anchor: str | None
    end_reason: str
    scheduled_minutes: int
    active_minutes: int
    meal_suggestion: str | None
    evening: Slot | None = None


@dataclass
class Schedule:
    pace: DailyPace
    visits: list[Visit]
    days: list[DaySummary]
    leaders: list[Candidate]
    exclusions: Counter


def place_type(place):
    categories = set(place["category_ids"])
    if NIGHTLIFE in categories:
        return "nightlife"
    for text in (place["name"], (place.get("description") or "")[:180]):
        for kind, pattern in TYPE_HINTS.items():
            if re.search(pattern, text, flags=re.I):
                return kind
    for category, kind in ((5, "restaurant"), (7, "shop"), (9, "viewpoint"), (4, "park")):
        if category in categories:
            return kind
    return "landmark" if categories & {1, 2} else "other"


def daily_pace(trip):
    option = TRAVEL_PACES[trip.get("travel_pace", DEFAULT_TRAVEL_PACE)]
    profile = PACE_PROFILES[option.code]
    youngest = min(trip["child_ages"], default=None)
    limit, effort, speed, closing = option.maximum, profile.effort, 4.2, 21
    if youngest is not None:
        if youngest < 6:
            limit, effort, speed, closing = 4, 340, 3.0, 18
        elif youngest < 12:
            limit, effort, speed, closing = 5, 385, 3.4, 19
        else:
            limit, effort, speed, closing = 6, 420, 3.8, 20
    maximum = min(option.maximum, limit)
    if youngest is None and NIGHTLIFE in trip["category_ids"]:
        closing = 24
    return DailyPace(option, profile.start, closing, youngest, min(option.minimum, maximum - 1),
                     maximum, min(profile.effort, effort), profile.family_pause if youngest is not None else profile.pause,
                     profile.family_lunch if youngest is not None else profile.lunch, speed)


def make_candidates(trip, places):
    candidates, restaurants, exclusions = {}, [], Counter()
    interests = set(trip["category_ids"])
    for place in places:
        categories = set(place["category_ids"])
        if place["city_id"] != trip["city_id"] or not categories or proximity(trip, place) is None:
            exclusions["місто, категорії або координати"] += 1
            continue
        if ((trip["child_ages"] and (NIGHTLIFE in categories or place.get("child_friendly") is False))
                or (trip["has_pets"] and place.get("pet_friendly") is False)):
            exclusions["сімейні обмеження або тварини"] += 1
            continue
        kind = place_type(place)
        if kind == "nightlife" and NIGHTLIFE not in interests:
            exclusions["нічне життя без відповідного інтересу"] += 1
            continue
        # Збіг широкої категорії не замінює фактичний тип об’єкта.
        category = TYPE_CATEGORIES.get(kind) or min(categories & interests or categories)
        relevant = categories & interests
        if kind in EVENT_TYPES | {"shop", "restaurant"}:
            relevant &= {category}
        if kind in EVENT_TYPES | {"shop"} and not relevant:
            exclusions["події або шопінг без відповідного інтересу"] += 1
            continue
        _, type_value, standard, family = TYPES[kind]
        views = place.get("popularity_views")
        popularity = min(11, 2.15 * log10(1 + views)) if views is not None else 1.25
        evidence = bool(place.get("wikidata_id")) + bool(place.get("wikipedia")) + 0.5 * bool(place.get("description"))
        candidate = Candidate(place, kind, category, family if trip["child_ages"] else standard,
                              venue_cost(place, trip["currency"]), Rating(6 if relevant else 0, popularity,
                              type_value + evidence, constraints=-2 if kind in EVENT_TYPES else 0))
        if kind == "restaurant":
            restaurants.append(candidate)
        else:
            candidates[place["id"]] = candidate
    return candidates, restaurants, exclusions


def day_windows(trip, city_start, city_end, pace):
    day = city_start.date()
    while day <= trip["end_date"] and day <= city_end.date():
        midnight = datetime.combine(day, time.min)
        opening = max(city_start, datetime.combine(day, pace.opening))
        closing = min(city_end, midnight + timedelta(hours=pace.closing_hour))
        if opening < closing:
            lunch_start = datetime.combine(day, time(12, 30))
            lunch_end = lunch_start + timedelta(minutes=pace.lunch)
            lunch = (lunch_start, lunch_end) if opening <= lunch_start and lunch_end <= closing else None
            yield Day(day, (day - trip["start_date"]).days + 1, opening, closing, lunch)
        day += timedelta(days=1)


def candidate_price(candidate, currency):
    if candidate.cost.currency == currency and candidate.cost.value is not None:
        return candidate.cost.value
    return Decimal(0)


def affordable(candidate, currency, available):
    cost = candidate.cost
    return ((available > 0 or (cost.value == 0 and cost.currency == currency))
            and candidate_price(candidate, currency) <= max(available, Decimal(0)))


def movement_minutes(distance, speed, *, first=False):
    if first and distance >= 1.8:
        return 12 + ceil(distance * 60 / 16)
    return 5 + ceil(distance * 60 / speed)


def find_slot(candidate, day, point, pointer, speed, pause, deadline):
    distance = proximity(point, candidate.place)
    movement = movement_minutes(distance, speed, first=pointer == day.opening)
    travel_time = timedelta(minutes=movement + pause)
    earliest = pointer + travel_time
    if day.lunch and pointer < day.lunch[1] and earliest > day.lunch[0]:
        earliest = day.lunch[1] + travel_time
    finish_by = min(day.closing, deadline(candidate.place)) if deadline else day.closing
    midnight = datetime.combine(day.date, time())
    hours, verified = hours_for_day(candidate.place.get("opening_hours"), day.date.weekday())
    for start_min, end_min in hours:
        start = max(earliest, midnight + timedelta(minutes=start_min))
        end_by = min(finish_by, midnight + timedelta(minutes=end_min))
        if day.lunch and start < day.lunch[1] and start + timedelta(minutes=candidate.duration) > day.lunch[0]:
            start = day.lunch[1]
        end = start + timedelta(minutes=candidate.duration)
        if end <= end_by:
            wait = (start - earliest).total_seconds() / 60
            return Slot(candidate, start, end, distance, movement, pause, verified, wait)
    return None


def choose_anchors(days, leaders, point, trip, available, speed, effort, deadline):
    chosen = {}
    selected_ids = set()
    selected_places = []
    used_categories = Counter()
    for day in sorted(days, key=lambda day: (-(day.closing - day.opening), day.date)):
        options = []
        for candidate in leaders:
            place = candidate.place
            if (place["id"] in selected_ids or candidate.kind in EVENT_TYPES
                    or not affordable(candidate, trip["currency"], available)):
                continue
            slot = find_slot(candidate, day, point, day.opening, speed, 0, deadline)
            if not slot or slot.movement + candidate.duration > effort:
                continue
            # Місто поділяється на дні після відбору за цінністю, а не за відстанню до готелю.
            nearest = min((proximity(place, earlier) for earlier in selected_places), default=None)
            variety = 0 if nearest is None else min(3, max(-3, (nearest - 1.2) * 2))
            score = candidate.rating.total + variety - 0.6 * used_categories[candidate.category]
            options.append((-score, place["id"], slot))
        if options:
            _, identifier, slot = min(options, key=lambda item: item[:2])
            chosen[day.date] = slot
            selected_ids.add(identifier)
            selected_places.append(slot.candidate.place)
            used_categories[slot.candidate.category] += 1
            available -= candidate_price(slot.candidate, trip["currency"])
    return chosen


def visit_rating(slot, used, trip, anchor=None):
    candidate = slot.candidate
    cluster_distance = proximity(anchor, candidate.place) if anchor else 0
    variety = 1.8 if not used[candidate.category] else -min(5, used[candidate.category] * 1.4)
    constraints = -(0 if slot.hours_verified else 0.6) - min(2, slot.wait / 45)
    if candidate.cost.value is not None and candidate.cost.currency == trip["currency"]:
        constraints -= min(3, float(candidate.cost.value / trip["budget"]) * 10)
    distance = -min(3, slot.distance * 0.7) - min(2, cluster_distance * 0.35)
    return replace(candidate.rating, category=variety, distance=distance,
                   constraints=candidate.rating.constraints + constraints)


def make_visit(day, order, slot, rating, trip, is_anchor):
    candidate, place = slot.candidate, slot.candidate.place
    notes = ["Центр цього дня." if is_anchor else "Доповнення до маршруту цього дня.",
             "Орієнтовний час відвідування й переміщення."]
    if rating.interests:
        notes.append("Збіг з інтересами.")
    if place.get("popularity_views") is not None:
        notes.append(f"Pageviews: {place['popularity_views']}.")
    if not slot.hours_verified:
        notes.append("Уточніть години роботи.")
    if trip["has_pets"] and place.get("pet_friendly") is not True:
        notes.append("Уточніть доступ із твариною.")
    if trip["child_ages"] and place.get("child_friendly") is not True:
        notes.append("Придатність для дітей не підтверджено.")
    if candidate.kind in EVENT_TYPES:
        notes.append("Огляд місця. Сеанс, вистава або концерт не підтверджені.")
    if slot.pause:
        notes.append(f"Коротка перерва перед відвідуванням: {slot.pause} хв.")
    return Visit(day.number, order, day.date, place, slot.start.time(), candidate.duration, slot.distance,
                 slot.movement, slot.pause, candidate.cost, tuple(notes), candidate.kind, rating)


def lunch_location(day, restaurants, day_visits, used):
    if not day.lunch or not day_visits:
        return None
    point = next((visit.place for visit in reversed(day_visits) if visit.start < day.lunch[0].time()), day_visits[0].place)
    midnight = datetime.combine(day.date, time())
    start, end = (int((value - midnight).total_seconds() // 60) for value in day.lunch)
    options = []
    for candidate in restaurants:
        place = candidate.place
        distance = proximity(point, place)
        hours, verified = hours_for_day(place.get("opening_hours"), day.date.weekday())
        if (place["id"] not in used and distance <= 0.6 and verified
                and any(opens <= start and end <= closes for opens, closes in hours)):
            options.append((distance, place["id"], place["name"]))
    if options:
        _, identifier, name = min(options)
        used.add(identifier)
        return name
    return None


def evening_suggestions(summaries, visits, candidates, trip, pace, origin, used, deadline):
    # Підказки добираємо після всіх денних відвідувань, щоб місце не повторювалося.
    by_day = {}
    for visit in visits:
        by_day.setdefault(visit.day, []).append(visit)
    interests = set(trip["category_ids"])
    options = [candidate for candidate in candidates
               if candidate.kind in EVENING_TYPES and candidate.category in interests and candidate.rating.total >= 7]
    for summary in summaries:
        day = summary.day
        day_visits = by_day.get(day.number, [])
        if pace.youngest is not None and len(day_visits) >= pace.maximum:
            yield summary
            continue
        pointer, point = day.opening, origin
        if day_visits:
            last = day_visits[-1]
            pointer = datetime.combine(day.date, last.start) + timedelta(minutes=last.duration)
            point = last.place
        ranked = []
        for candidate in options:
            if candidate.place["id"] in used or proximity(point, candidate.place) > 3:
                continue
            evening_start = datetime.combine(day.date, time(18 if candidate.kind == "nightlife" else 17))
            slot = find_slot(candidate, day, point, max(pointer, evening_start),
                             pace.speed, pace.pause if day_visits else 0, deadline)
            if slot and summary.active_minutes + slot.movement + candidate.duration <= pace.effort:
                score = candidate.rating.total - min(3, slot.distance) - (0 if slot.hours_verified else 0.6)
                ranked.append((-score, candidate.place["id"], slot))
        if ranked:
            _, identifier, slot = min(ranked, key=lambda item: item[:2])
            used.add(identifier)
            summary = replace(summary, evening=slot)
        yield summary


def schedule(trip, places, city_start, city_end, anchor, available, *, deadline=None):
    pace = daily_pace(trip)
    if city_start is None or city_end is None or city_start >= city_end:
        return Schedule(pace, [], [], [], Counter())
    limit, effort, pause, speed = pace.maximum, pace.effort, pace.pause, pace.speed
    candidates, restaurants, exclusions = make_candidates(trip, places)
    evenings = [candidates.pop(identifier) for identifier, candidate in list(candidates.items())
                if candidate.kind == "nightlife"]
    leaders = sorted(candidates.values(), key=lambda item: (-item.rating.total, item.place["id"]))
    anchor_pool = [item for item in leaders if item.rating.total >= 7
                   and item.kind in {"landmark", "museum", "viewpoint", "park", "amusement"}]
    days = list(day_windows(trip, city_start, city_end, pace))
    point = anchor if proximity(trip, anchor) is not None else trip
    anchors = choose_anchors(days, anchor_pool, point, trip, available, speed, effort, deadline)
    reserved = {slot.candidate.place["id"]: slot.candidate for slot in anchors.values()}
    used_categories, used_types, meals = Counter(), Counter(), set()
    visits, summaries = [], []
    for day in days:
        planned_anchor = anchors.get(day.date)
        cluster = planned_anchor.candidate.place if planned_anchor else None
        day_visits = []
        pointer, location, work = day.opening, point, 0
        reason = "Досягнуто денного ліміту відвідувань."
        for order in range(1, limit + 1):
            # Залишаємо час і бюджет для центру дня та для центрів інших днів.
            short_pause = pause if order > 1 else 0
            reserved_cost = sum((candidate_price(c, trip["currency"]) for c in reserved.values()), Decimal(0))
            options = []
            blockers = Counter()
            for identifier, candidate in candidates.items():
                if identifier in reserved and (planned_anchor is None or identifier != planned_anchor.candidate.place["id"]):
                    blockers["місця заплановано на інші дні"] += 1
                    continue
                if (candidate.kind in EVENT_TYPES and any(used_types[kind] for kind in EVENT_TYPES)
                        or candidate.kind == "shop" and used_types["shop"]):
                    blockers["ліміт однотипних місць"] += 1
                    continue
                is_anchor = planned_anchor is not None and candidate is planned_anchor.candidate
                if cluster is not None and not is_anchor and proximity(cluster, candidate.place) > 3:
                    blockers["місця поза районом дня"] += 1
                    continue
                left = available - reserved_cost + (candidate_price(candidate, trip["currency"]) if is_anchor else 0)
                if not affordable(candidate, trip["currency"], left):
                    blockers["плановий бюджет"] += 1
                    continue
                slot = find_slot(candidate, day, location, pointer, speed, short_pause, deadline)
                if not slot:
                    blockers["години роботи або вільний час"] += 1
                    continue
                if work + slot.movement + candidate.duration > effort:
                    blockers["денне навантаження"] += 1
                    continue
                if planned_anchor and not is_anchor:
                    next_anchor = find_slot(planned_anchor.candidate, day, candidate.place, slot.end,
                                            speed, pause, deadline)
                    if (order == limit or not next_anchor or next_anchor.start > planned_anchor.start
                            or work + slot.movement + candidate.duration + next_anchor.movement
                            + planned_anchor.candidate.duration > effort):
                        blockers["час до відвідування центру дня"] += 1
                        continue
                rating = visit_rating(slot, used_categories, trip, cluster)
                if is_anchor or rating.total >= 3:
                    # Центр дня має пріоритет, якщо його початок близький. Інакше використаємо вільний час.
                    priority = (-1 if is_anchor and (slot.start - pointer).total_seconds() <= 60 * 75 else
                                1 if is_anchor else 0)
                    options.append((priority, -rating.total, identifier, slot, rating, is_anchor))
                else:
                    blockers["низький рейтинг після врахування обмежень"] += 1
            if not options:
                reasons = sorted(blockers, key=lambda title: (-blockers[title], title))
                reason = ("Основні причини завершення дня — " + ", ".join(reasons[:2]) + "."
                          if reasons else "Усі відібрані місця вже відвідано.")
                break
            _, _, identifier, slot, rating, is_anchor = min(options, key=lambda item: item[:3])
            day_visits.append(make_visit(day, order, slot, rating, trip, is_anchor))
            work += slot.movement + slot.candidate.duration
            used_categories[slot.candidate.category] += 1
            used_types[slot.candidate.kind] += 1
            available -= candidate_price(slot.candidate, trip["currency"])
            pointer, location = slot.end, slot.candidate.place
            candidates.pop(identifier)
            if is_anchor:
                planned_anchor = None
                reserved.pop(identifier)
        original = anchors.get(day.date)
        if original:
            reserved.pop(original.candidate.place["id"], None)
        if not day_visits:
            day = replace(day, lunch=None)
        scheduled_until = max(pointer, day.lunch[1]) if day.lunch else pointer
        elapsed = int((scheduled_until - day.opening).total_seconds() // 60)
        actual_anchor = next((v.place["name"] for v in day_visits if v.notes[0] == "Центр цього дня."), None)
        summaries.append(DaySummary(day, actual_anchor, reason, elapsed, work,
                                    lunch_location(day, restaurants, day_visits, meals)))
        visits.extend(day_visits)
    remaining = [*candidates.values(), *restaurants, *evenings]
    summaries = list(evening_suggestions(summaries, visits, remaining, trip, pace, point, meals, deadline))
    return Schedule(pace, visits, summaries, leaders[:8], exclusions)
