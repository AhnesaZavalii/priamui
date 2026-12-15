"""Детермінований розклад відвідувань за локальним часом міста."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import ceil, log10
import re
from urllib.parse import urlsplit

from services.itinerary_selection import Cost, proximity
from services.price_estimates import entry_cost
from services.place_quality import Assessment, REGIONAL_TYPES, TYPES, assess
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES, TravelPace


WEEK = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
NIGHTLIFE = 11
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Дати, які є святковими майже скрізь. Рухомі та національні свята без даних про країну не вгадуємо.
FIXED_HOLIDAYS = {(1, 1), (12, 25)}
MONTH_PATTERN = "|".join(MONTHS)
DATE = re.compile(rf"\b({MONTH_PATTERN})\s+(\d{{1,2}})(?:\s*-\s*(?:({MONTH_PATTERN})\s+)?(\d{{1,2}}))?\b")
RULE = re.compile(
    r"(?P<selector>.*?)\s*(?P<hours>off|closed|\d\d:\d\d-\d\d:\d\d"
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
    # Складові відрізка: тривалість візиту включає обід і відпочинок, а сторінка показує їх окремо.
    lunch_minutes: int = 0
    rest_minutes: int = 0
    return_minutes: int = 0
    hours_verified: bool = True
    holiday_risk: bool = False
    origin: str = "previous"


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


def inside(on, start, end):
    """Чи потрапляє дата в проміжок «місяць-день», зокрема такий, що переходить через кінець року."""
    point = (on.month, on.day)
    return start <= point <= end if start <= end else point >= start or point <= end


@dataclass(frozen=True)
class Selector:
    months: frozenset
    ranges: frozenset
    days: frozenset
    holidays: bool

    def applies(self, on, weekday):
        """Чи діє правило цього дня. Без дати місяці й конкретні дати перевірити неможливо."""
        if (self.months or self.ranges) and on is None:
            raise ValueError
        if self.months and on.month not in self.months:
            return False
        if self.ranges and not any(inside(on, start, end) for start, end in self.ranges):
            return False
        if not self.days and not self.holidays:
            return True
        # PH перевіряємо лише для дат, однакових у більшості країн. Інші свята невідомі.
        holiday = self.holidays and on is not None and (on.month, on.day) in FIXED_HOLIDAYS
        return weekday in self.days or holiday


def parse_selector(text):
    text = text.replace(":", " ").strip()
    ranges = {((MONTHS.index(first) + 1, int(start)), (MONTHS.index(last or first) + 1, int(end or start)))
              for first, start, last, end in DATE.findall(text)}
    months, days, holidays = set(), set(), False
    for item in (item for token in DATE.sub(" ", text).split() for item in token.split(",")):
        first, separator, last = item.partition("-")
        if item == "PH":
            holidays = True
        elif first in MONTHS:
            start = MONTHS.index(first)
            end = MONTHS.index(last) if separator else start
            months.update((start + offset) % 12 + 1 for offset in range((end - start) % 12 + 1))
        elif item:
            days |= weekdays(item)
    return Selector(frozenset(months), frozenset(ranges), frozenset(days), holidays)


def parse_rules(value):
    """Повертає правила (селектор, періоди або None для off) і ознаку нерозпізнаних фрагментів."""
    rules, unknown = [], False
    for clause in re.sub(r'"[^"]*"', "", value).split(";"):
        if not clause.strip():
            continue
        matched = RULE.fullmatch(clause.strip())
        if not matched:
            unknown = True
            continue
        try:
            selector = parse_selector(matched["selector"])
            if matched["hours"] in ("off", "closed"):
                rules.append((selector, None))
                continue
            periods = [tuple(map(minute, item.strip().split("-"))) for item in matched["hours"].split(",")]
            if any(start == end or start == 1440 for start, end in periods):
                raise ValueError
            rules.append((selector, periods))
        except ValueError:
            unknown = True
    return rules, unknown


def periods_on(rules, on, weekday):
    """Періоди дня за порядком OSM: пізніше правило перекриває раніше. None, якщо жодне не діє."""
    result, unknown, closed = None, False, False
    for selector, periods in rules:
        try:
            if selector.applies(on, weekday):
                result = periods or []
                # Закриття на конкретну дату чи свято не скасовує пізніше загальне правило для днів тижня.
                closed |= periods is None and bool(selector.ranges or selector.holidays)
        except ValueError:
            unknown = True
    return ([] if closed else result), unknown


def hours_for_day(value, weekday, on=None):
    """Вікна відкриття в хвилинах і ознака підтверджених годин. `on` додає місяці, дати та PH."""
    if value and value.strip() == "24/7":
        return [(0, 1440)], True
    rules, unknown = parse_rules(value or "")
    unknown |= not value
    today, today_unknown = periods_on(rules, on, weekday)
    yesterday, yesterday_unknown = periods_on(rules, on - timedelta(days=1) if on else None, (weekday - 1) % 7)
    unknown |= today_unknown or yesterday_unknown
    windows = [(start, end if start < end else 1440) for start, end in today or ()]
    windows += [(0, end) for start, end in yesterday or () if start > end > 0]
    if today == [] and not windows:
        return [], True
    if not windows and unknown and (today_unknown or not any(periods for _, periods in rules)):
        return [(0, 1440)], False
    return sorted(windows), not unknown


def holiday_unconfirmed(value, on):
    """Для 1 січня та 25 грудня години вважаються підтвердженими лише за явного правила на ці дати."""
    if (on.month, on.day) not in FIXED_HOLIDAYS or (value or "").strip() == "24/7":
        return False
    if not value:
        return True
    rules, _ = parse_rules(value)
    return not any(selector.holidays or selector.ranges for selector, _ in rules)


TYPE_CATEGORIES = {"museum": 3, "large_museum": 3, "small_museum": 3, "amusement": 6,
                   "water_park": 6, "small_amusement": 6, "zoo": 6, "restaurant": 5, "shop": 7, "viewpoint": 9, "park": 4, "nightlife": 11}
EVENING_TYPES = {"park", "restaurant", "viewpoint", "nightlife"}
INDOOR = {"museum", "small_museum", "large_museum", "palace", "amusement", "zoo", "church", "cathedral"}
# Місця, які у святковий день часто зачиняють. Культові споруди зазвичай відкриті.
HOLIDAY_CLOSURE_KINDS = INDOOR - {"church", "cathedral"}
# Музей і палац, у приміщенні якого він працює, можуть бути двома записами одного відвідування.
MUSEUM_KINDS = {"museum", "large_museum", "small_museum"}
SAME_SITE_KM = 0.25
GENERIC_WORDS = {"museum", "musee", "musée", "museo", "palace", "palais", "castle", "chateau", "national", "royal",
                 "tower", "garden", "gardens", "jardin", "square", "place", "plaza", "bridge", "memorial", "central",
                 "saint", "saints", "church", "cathedral", "basilica", "eglise", "chapel", "chapelle", "monument",
                 "statue", "fountain", "park", "parc", "gallery", "centre", "center", "city", "grand", "grande", "petit", "petite",
                 "great", "little", "cathédrale", "basilique", "église", "maison", "tomb", "tombeau",
                 "палац", "музей", "собор", "церква", "базиліка", "сад", "сади", "парк", "вежа", "арка", "площа",
                 "міст", "замок", "галерея", "центр", "велика", "великий", "мала", "малий", "королівський",
                 "національний", "старий", "новий", "нова"}
# Види, з яких складається відвідування одного комплексу (споруда, її музей, сад, монумент).
SITE_KINDS = MUSEUM_KINDS | {"palace", "landmark", "monument", "building", "cathedral", "church", "park", "viewpoint"}
LARGE_SITE_EXTRA = {"palace": 75, "park": 40, "zoo": 45, "district": 30}
DAY_RADIUS_KM = 3
LUNCH_DELAY = 60
LONG_VISIT = 120
NEARNESS_PENALTY = 2.5
# Центр дня обираємо за цінністю всього району, а не лише за оцінкою однієї пам’ятки.
CLUSTER_KM = 2
# Центри різних днів мають бути в різних районах, щоб сусідні пам’ятки не розкидати по днях.
ANCHOR_SPACING_KM = 1.2
CLUSTER_WEIGHT = 0.25
CLUSTER_FLOOR = 18
CLUSTER_MAX = 6
EXCURSION_CLUSTER = 6
THEME_PARK_INTEREST = 4
FAMILY_KINDS = {"zoo", "park", "amusement", "small_amusement", "water_park"}
EXCURSION_MINIMUM = 180
EXCURSION_REST = 30
# Найвідоміші місця отримують додаткову вагу понад базову оцінку, щоб серед багатьох головних об’єктів
# першими обиралися ті, заради яких їдуть до міста.
FAME_BASELINE = 40
FAME_WEIGHT = 0.5
RENOWNED_FAME = 46
PROMOTE_RADIUS_KM = 5
# Вежі та оглядові майданчики найкраще відвідувати ввечері (захід сонця, підсвічування).
EVENING_VISIT = time(17)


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
    quality: Assessment
    excursion: bool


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
    return_minutes: int = 0
    lunch_minutes: int = 0
    rest_minutes: int = 0
    holiday_risk: bool = False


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


def visit_duration(quality, trip):
    family = bool(trip["child_ages"])
    minutes = TYPES[quality.kind][3 if family else 2]
    pace = trip.get("travel_pace", DEFAULT_TRAVEL_PACE)
    if quality.kind == "amusement":
        minutes = 390 if quality.tier == 1 else 300
        if family and min(trip["child_ages"]) < 6:
            minutes = 270 if pace == "relaxed" else 300
    elif quality.kind in {"street", "passage", "building", "monument", "park", "viewpoint"}:
        minutes += {"relaxed": 5, "balanced": 0, "active": -5}[pace]
    # Головні комплекси (палаци, великі парки, зоопарки) мають кілька залів, садів і черг, тож типового часу мало.
    if quality.tier == 1:
        minutes += LARGE_SITE_EXTRA.get(quality.kind, 0)
    elif quality.tier == 2 and quality.kind == "palace":
        minutes += LARGE_SITE_EXTRA["palace"] // 2
    return minutes


def make_candidates(trip, places):
    candidates, restaurants, exclusions = {}, [], Counter()
    interests = set(trip["category_ids"])
    for place in places:
        categories = set(place["category_ids"])
        regional = place["city_id"] != trip["city_id"]
        distance = proximity(trip, place)
        if (not categories or distance is None or regional and
                (place.get("nearby_for") != trip["city_id"] or distance > 50)):
            exclusions["місто, категорії або координати"] += 1
            continue
        meta = place.get("tourism_metadata") or {}
        dog = meta.get("tags", {}).get("dog")
        if ((trip["child_ages"] and (NIGHTLIFE in categories or place.get("child_friendly") is False))
                or trip["has_pets"] and (place.get("pet_friendly") is False or dog == "no")):
            exclusions["сімейні обмеження або тварини"] += 1
            continue
        quality = assess(place)
        kind = quality.kind
        if not quality.tier:
            exclusions[quality.reason] += 1
            continue
        category = TYPE_CATEGORIES.get(kind) or min(categories & interests or categories)
        relevant = bool(interests & (categories | {category}))
        if kind in {"nightlife", "shop", "amusement", "water_park", "small_amusement", "zoo", "restaurant"}:
            relevant = category in interests
        if ((kind in {"nightlife", "shop"} and not relevant)
                or (interests - {5, 11} and not relevant and kind != "restaurant")
                or (regional and (kind not in REGIONAL_TYPES or quality.tier == 3))
                or (kind == "amusement" and quality.tier == 3)):
            exclusions["тип, інтереси або значущість виїзду"] += 1
            continue
        # Сусіднє селище в межах міської зони не потребує окремого дня: вирішує відстань.
        excursion = kind == "amusement" or distance > 10
        if excursion and quality.tier == 3:
            exclusions["занадто далеко для короткої зупинки"] += 1
            continue
        popularity = quality.parts["перегляди"]
        # Для сімей з дітьми додаємо вагу видам відпочинку, де зазвичай є що робити дітям.
        family_bonus = 1.5 if trip["child_ages"] and kind in FAMILY_KINDS else 0
        renown = max(0, fame(place) - FAME_BASELINE) * FAME_WEIGHT if quality.tier == 1 else 0
        rating = Rating(6 if relevant else 0, popularity / 4, (quality.score - popularity) / 4 + family_bonus + renown)
        duration = visit_duration(quality, trip)
        if excursion and kind != "amusement":
            # Виїзд вартий дороги лише за достатнього часу на місці. Головні комплекси потребують більше.
            duration = max(duration, EXCURSION_MINIMUM + 60 * (quality.tier == 1))
        candidate = Candidate(place, kind, category, duration,
                              entry_cost(place, kind, trip), rating, quality, excursion)
        if kind == "restaurant":
            restaurants.append(candidate)
        else:
            candidates[place["id"]] = candidate
    drop_same_site(candidates, interests, exclusions)
    return candidates, restaurants, exclusions


def site_words(place):
    # Лише повні слова з п’яти літер, без загальних слів «museum» чи «palace». Альтернативні назви
    # з Wikidata допомагають зіставити записи різними мовами.
    names = [place["name"], *(place.get("tourism_metadata") or {}).get("alt_names", ())]
    return {word for name in names for word in re.findall(r"[^\W\d_]{5,}", (name or "").casefold())} - GENERIC_WORDS


def shared_site(first, second):
    """Усі характерні слова коротшої назви мають входити до довшої: «Louvre Palace» і «Louvre Museum»,
    але не «Музей мистецтва та історії» і «Музей сучасного мистецтва»."""
    shorter, longer = sorted((first, second), key=len)
    return bool(shorter) and shorter <= longer


def drop_same_site(candidates, interests, exclusions):
    """Прибирає один із двох записів лише за трьох умов: різні види об’єктів одного комплексу
    (споруда, її музей, сад чи монумент), відстань до 250 м, спільне характерне слово в назвах.
    Збіг координат або початку слова сам по собі нічого не доводить."""
    sites = sorted((c for c in candidates.values() if c.kind in SITE_KINDS), key=lambda c: c.place["id"])
    words = {c.place["id"]: site_words(c.place) for c in sites}

    def fits(candidate):
        if candidate.kind in MUSEUM_KINDS:
            return candidate.category in interests
        return bool(interests & set(candidate.place["category_ids"]))

    for index, first in enumerate(sites):
        for second in sites[index + 1:]:
            if (first.place["id"] not in candidates or second.place["id"] not in candidates
                    or first.kind == second.kind
                    or not shared_site(words[first.place["id"]], words[second.place["id"]])
                    or proximity(first.place, second.place) > SAME_SITE_KM):
                continue
            # Залишаємо запис, який відповідає інтересам, потім той, що має відомі години роботи, потім вищу оцінку.
            loser = min(first, second, key=lambda c: (fits(c), bool(c.place.get("opening_hours")),
                                                      c.rating.total, -c.place["id"]))
            winner = candidates[(second if loser is first else first).place["id"]]
            del candidates[loser.place["id"]]
            exclusions["імовірно те саме відвідування, що й інший запис"] += 1
            if loser.place.get("wikidata_id"):
                # Частини комплексу можуть посилатися на видалений запис, тож залишений успадковує його ідентифікатор.
                meta = winner.place.get("tourism_metadata") or {}
                merged = [*meta.get("merged_ids", ()), loser.place["wikidata_id"]]
                candidates[winner.place["id"]] = replace(
                    winner, place={**winner.place, "tourism_metadata": {**meta, "merged_ids": merged}})


PARK_TYPES = {"amusement", "small_amusement", "water_park"}


def park_site(place):
    try:
        site = urlsplit(place.get("website_url") or "")
        return (site.hostname or "").removeprefix("www."), site.path in ("", "/")
    except ValueError:
        return "", False


def same_complex(first, second):
    # P361/P527 пов’язують об’єкти комплексу. Спільний район або близькість самі по собі недостатні.
    if first.kind in PARK_TYPES and second.kind in PARK_TYPES:
        host, root = park_site(first.place)
        other_host, other_root = park_site(second.place)
        if host and host == other_host and (root or other_root) and proximity(first.place, second.place) <= 1.5:
            # У кеші WDQS до збагачення може бути лише офіційний сайт. Домен має збігатися з назвою.
            brand = host.split(".")[0].replace("-", "")
            for park in (first, second):
                aliases = (park.place.get("tourism_metadata") or {}).get("alt_names", ())
                if any(re.sub(r"[\W_]", "", name.casefold()) == brand for name in (park.place["name"], *aliases)):
                    return True
    for whole, part in ((first, second), (second, first)):
        if whole.kind not in MUSEUM_KINDS | {"amusement", "small_amusement", "water_park", "zoo",
                                            "palace", "landmark", "park"}:
            continue
        parent = whole.place.get("wikidata_id")
        child = part.place.get("wikidata_id")
        if not parent or not child:
            return False
        whole_meta = whole.place.get("tourism_metadata") or {}
        part_meta = part.place.get("tourism_metadata") or {}
        parents = {parent, *whole_meta.get("merged_ids", ())}
        if parents & set(part_meta.get("part_of", ())) or child in whole_meta.get("has_parts", ()):
            return proximity(whole.place, part.place) <= 3
    return False


def centroid(places):
    if not places:
        return None
    return {"latitude": sum(float(p["latitude"]) for p in places) / len(places),
            "longitude": sum(float(p["longitude"]) for p in places) / len(places)}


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


def movement_minutes(distance, speed):
    if distance >= 1.8:
        return 12 + ceil(distance * 60 / 16)
    return 5 + ceil(distance * 60 / speed)


def find_slot(candidate, day, point, pointer, speed, pause, deadline):
    distance = proximity(point, candidate.place)
    movement = movement_minutes(distance, speed)
    if candidate.excursion:
        movement = 20 + ceil(distance * 60 / 35)
    travel_time = timedelta(minutes=movement + pause)
    earliest = pointer + travel_time
    if day.lunch and pointer < day.lunch[1] and earliest > day.lunch[0]:
        earliest = day.lunch[1] + travel_time
    finish_by = min(day.closing, deadline(candidate.place)) if deadline else day.closing
    midnight = datetime.combine(day.date, time())
    opening_hours = candidate.place.get("opening_hours")
    hours, verified = hours_for_day(opening_hours, day.date.weekday(), day.date)
    if not verified and candidate.kind in INDOOR:
        hours = [(max(a, 600), min(b, 1080)) for a, b in hours]
    # Для 1 січня й 25 грудня загальний графік без правила на свята не підтверджує роботу закладу.
    holiday_risk = candidate.kind in HOLIDAY_CLOSURE_KINDS and bool(hours) and holiday_unconfirmed(opening_hours, day.date)
    # У тривалість тематичного парку перерви вже входять, для інших виїздів відпочинок додається окремо.
    rest = EXCURSION_REST if candidate.excursion and candidate.kind != "amusement" else 0
    if candidate.excursion:
        finish_by = min(finish_by, day.closing - timedelta(minutes=movement))
    for start_min, end_min in hours:
        start = max(earliest, midnight + timedelta(minutes=start_min))
        end_by = min(finish_by, midnight + timedelta(minutes=end_min + rest))
        lunch = 0
        if day.lunch and start < day.lunch[1] and start + timedelta(minutes=candidate.duration) > day.lunch[0]:
            # Довге відвідування, що починається до обіду, не відкладаємо на другу половину дня: обід
            # переноситься на час одразу після нього, якщо це не пізніше ніж на годину.
            overrun = start + timedelta(minutes=candidate.duration) - day.lunch[0]
            if start < day.lunch[0] and (candidate.excursion or (
                    candidate.duration >= LONG_VISIT and overrun <= timedelta(minutes=LUNCH_DELAY))):
                lunch = int((day.lunch[1] - day.lunch[0]).total_seconds() / 60)
            else:
                start = day.lunch[1]
        # Відпочинок у довгому виїзді входить у проміжок, але не в час, який відвідувач проводить на об’єкті.
        end = start + timedelta(minutes=candidate.duration + lunch + rest)
        if end <= end_by:
            wait = (start - earliest).total_seconds() / 60
            return Slot(candidate, start, end, distance, movement, pause, verified and not holiday_risk, wait,
                        movement if candidate.excursion else 0, lunch, rest, holiday_risk)
    return None


def visit_rating(slot, used, trip, anchor=None):
    candidate = slot.candidate
    cluster_distance = proximity(anchor, candidate.place) if anchor else 0
    variety = 1.8 if not used[candidate.category] else -min(5, used[candidate.category] * 1.4)
    constraints = -(0 if slot.hours_verified else 0.6) - min(2, slot.wait / 45)
    if candidate.cost.value is not None and candidate.cost.currency == trip["currency"]:
        constraints -= min(3, float(candidate.cost.value / trip["budget"]) * 10)
    distance = 0 if candidate.kind == "amusement" else -min(3, slot.distance * 0.7) - min(2, cluster_distance * 0.35)
    return replace(candidate.rating, category=variety, distance=distance,
                   constraints=candidate.rating.constraints + constraints)


def make_visit(day, order, slot, rating, trip, is_anchor, first_origin="centre"):
    candidate, place = slot.candidate, slot.candidate.place
    notes = ["Центр цього дня." if is_anchor else "Доповнення до маршруту цього дня.",
             "Орієнтовний час відвідування й переміщення."]
    if rating.interests:
        notes.append("Збіг з інтересами.")
    notes.append(f"Tier {candidate.quality.tier} · {candidate.quality.reason}. {TYPES[candidate.kind][0].capitalize()}.")
    if candidate.quality.views is not None:
        notes.append(f"Pageviews: {candidate.quality.views}.")
    if candidate.excursion:
        notes.append(f"Зворотна дорога орієнтовно {slot.return_minutes} хв. Уточніть транспорт і його вартість.")
        if slot.rest_minutes:
            notes.append(f"У цей проміжок включено {slot.rest_minutes} хв на відпочинок.")
        returning = slot.end + timedelta(minutes=slot.return_minutes)
        notes.append(f"Повернення до міста орієнтовно о {returning:%H:%M}.")
        if candidate.cost.value is None:
            notes.append("Ціну входу не підтверджено.")
    if slot.lunch_minutes:
        notes.append(f"У цей проміжок включено {slot.lunch_minutes} хв на обід.")
    if slot.holiday_risk:
        notes.append("У святковий день роботу закладу не підтверджено.")
    if not slot.hours_verified:
        notes.append("Уточніть години роботи.")
    if trip["has_pets"] and place.get("pet_friendly") is not True:
        notes.append("Уточніть доступ із твариною.")
    if trip["child_ages"] and place.get("child_friendly") is not True:
        notes.append("Придатність для дітей не підтверджено.")
    if candidate.kind == "building" and not candidate.cost.value:
        # Для платного входу (відомого чи орієнтовного) порада «оглянути ззовні» суперечила б ціні.
        notes.append("Зазвичай достатньо оглянути ззовні.")
    if slot.pause:
        notes.append(f"Коротка перерва перед відвідуванням: {slot.pause} хв.")
    return Visit(day.number, order, day.date, place, slot.start.time(), candidate.duration + slot.lunch_minutes + slot.rest_minutes, slot.distance,
                 slot.movement, slot.pause, candidate.cost, tuple(notes), candidate.kind, rating,
                 slot.lunch_minutes, slot.rest_minutes, slot.return_minutes, slot.hours_verified, slot.holiday_risk,
                 "previous" if order > 1 else first_origin)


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
        hours, verified = hours_for_day(place.get("opening_hours"), day.date.weekday(), day.date)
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
        if any(v.kind == "amusement" or v.place.get("nearby_for") or v.distance_km > 10 for v in day_visits):
            yield summary
            continue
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


def fame(place):
    """Відомість місця без обмежень шкали оцінки: кількість мовних версій і перегляди статті."""
    meta = place.get("tourism_metadata") or {}
    languages = meta.get("languages", meta.get("sitelinks", 0)) or 0
    return 10 * log10(1 + languages) + 8 * log10(1 + (place.get("popularity_views") or 0) / 10)


def day_popularity(booked):
    """Цінність дня визначає найвідоміше місце; решта лише розв’язує рівність."""
    scores = sorted((fame(slot.candidate.place) for slot, _ in booked), reverse=True)
    return scores[0] + 0.001 * sum(scores[1:]) if scores else 0


def prefers_evening(candidate):
    """Вежі та оглядові майданчики плануємо на вечір. Ознаки беремо з типу й міток OSM, а не з назв."""
    if candidate.excursion or candidate.kind not in {"viewpoint", "landmark", "building", "monument"}:
        return False
    meta = candidate.place.get("tourism_metadata") or {}
    tags = meta.get("tags") or {}
    return (candidate.kind == "viewpoint" or tags.get("building") == "tower"
            or tags.get("man_made") in {"tower", "observation_tower"} or tags.get("tourism") == "viewpoint"
            or "tourism.sights.tower" in meta.get("categories", ()))


def retime(booked, day, point, pace, deadline, holiday_free):
    """Заново розставляє відвідування в тому самому порядку на заданий день. Вечірнє місце (якщо воно
    останнє) починається не раніше 17:00. None, якщо щось не вміщується або заклад у цей день не підтверджено."""
    result, location, pointer = [], point, day.opening
    for index, (slot, rating) in enumerate(booked):
        candidate = slot.candidate
        found = find_slot(candidate, day, location, pointer, pace.speed, pace.pause if result else 0, deadline)
        if found and index == len(booked) - 1 and index and prefers_evening(candidate):
            evening = datetime.combine(day.date, EVENING_VISIT)
            if found.start < evening:
                travel = timedelta(minutes=found.movement + found.pause)
                found = find_slot(candidate, day, location, evening - travel, pace.speed, pace.pause, deadline) or found
        if not found or (found.holiday_risk and holiday_free):
            return None
        result.append((found, rating))
        location, pointer = candidate.place, found.end
    return result


def retime_candidates(candidates, day, point, pace, deadline):
    """Розставляє задані місця дня в тому самому порядку. Місце, яке не вміщується в години дня, пропускається."""
    result, location, pointer = [], point, day.opening
    for index, candidate in enumerate(candidates):
        found = find_slot(candidate, day, location, pointer, pace.speed, pace.pause if result else 0, deadline)
        if found and index == len(candidates) - 1 and result and prefers_evening(candidate):
            evening = datetime.combine(day.date, EVENING_VISIT)
            if found.start < evening:
                travel = timedelta(minutes=found.movement + found.pause)
                found = find_slot(candidate, day, location, evening - travel, pace.speed, pace.pause, deadline) or found
        if not found:
            continue
        result.append((found, candidate.rating))
        location, pointer = candidate.place, found.end
    return result


def evening_last(booked, day, point, pace, deadline, holiday_free):
    """Ставить вежу чи оглядовий майданчик в кінець дня, якщо так усе вміщується в години роботи."""
    options = [item for item in booked if prefers_evening(item[0].candidate)]
    if not options or len(booked) < 2:
        return booked
    chosen = max(options, key=lambda item: fame(item[0].candidate.place))
    reordered = [item for item in booked if item is not chosen] + [chosen]
    return retime(reordered, day, point, pace, deadline, holiday_free) or booked


def assign_days_by_popularity(days, slots, anchors, reasons, retimed):
    """Кожен день розкладу (разом з коротшими першим і останнім) може отримати чужий набір відвідувань,
    якщо їх можна заново розставити за його годинами. Найвідоміші набори отримують найраніші дні."""
    blocks = sorted(days, key=lambda day: (-day_popularity(slots[day.date]), day.date))
    fitted = {(block.date, day.date): slots[block.date] if block is day else retimed(slots[block.date], day)
              for block in days for day in days}
    allowed = {block.date: [day for day in days if fitted[block.date, day.date] is not None] for block in blocks}

    def matchable(pending, taken):
        """Чи можна розставити решту блоків по вільних датах (пошук збільшувального шляху)."""
        owner = {}

        def place(block, seen):
            for day in allowed[block.date]:
                if day.date in taken or day.date in seen:
                    continue
                seen.add(day.date)
                if day.date not in owner or place(owner[day.date], seen):
                    owner[day.date] = block
                    return True
            return False

        return all(place(block, set()) for block in pending)

    chosen = {}
    for index, block in enumerate(blocks):
        # Найвідоміший день — на найраніший день, куди він підходить і де решта ще мають місце.
        day = next((day for day in allowed[block.date]
                    if day.date not in chosen and matchable(blocks[index + 1:], {*chosen, day.date})), None)
        if day is None:
            return
        chosen[day.date] = block
    moved = {day.date: (fitted[chosen[day.date].date, day.date], anchors.get(chosen[day.date].date),
                        reasons[chosen[day.date].date]) for day in days}
    for date_, (booked, first, blocked) in moved.items():
        slots[date_], reasons[date_] = booked, blocked
        if first is None:
            anchors.pop(date_, None)
        else:
            anchors[date_] = first


def promote_top_place(days, slots, anchors, retimed):
    """Якщо весь набір найвідомішого місця не можна поставити першим (наприклад, інші дні святкові й закриті),
    міняємо це місце на менш відоме з першого дня. Обидва дні мають лишитися коректними за годинами."""
    first = days[0]
    top = max(days, key=lambda day: (day_popularity(slots[day.date]), -day.number))
    if top is first or not slots[first.date]:
        return False
    star = max((item for item in slots[top.date] if not item[0].candidate.excursion),
               key=lambda item: fame(item[0].candidate.place), default=None)
    if star is None or slots[first.date][0][0].candidate.excursion:
        return False
    rest = [item for item in slots[top.date] if item is not star]
    near = centroid([item[0].candidate.place for item in rest]) or star[0].candidate.place
    swaps = sorted((item for item in slots[first.date] if fame(item[0].candidate.place) < fame(star[0].candidate.place)),
                   key=lambda item: proximity(near, item[0].candidate.place))
    def close_to(place, others):
        middle = centroid([item[0].candidate.place for item in others])
        return middle is None or proximity(middle, place) <= PROMOTE_RADIUS_KM

    for out in swaps:
        # Обмін не має розкидати день по різних кінцях міста.
        if not (close_to(star[0].candidate.place, [item for item in slots[first.date] if item is not out])
                and close_to(out[0].candidate.place, rest)):
            continue
        new_first = retimed([star if item is out else item for item in slots[first.date]], first)
        new_top = retimed([out if item is star else item for item in slots[top.date]], top)
        if new_first and new_top:
            if anchors.get(first.date) is out[0].candidate:
                anchors[first.date] = star[0].candidate
            if anchors.get(top.date) is star[0].candidate:
                anchors[top.date] = out[0].candidate
            slots[first.date], slots[top.date] = new_first, new_top
            return True
    return False


def order_days_by_popularity(days, slots, anchors, reasons, retimed):
    """Найвідоміші місця планують на перші дні."""
    assign_days_by_popularity(days, slots, anchors, reasons, retimed)
    if promote_top_place(days, slots, anchors, retimed):
        assign_days_by_popularity(days, slots, anchors, reasons, retimed)


def schedule(trip, places, city_start, city_end, anchor, available, *, deadline=None, layout=None):
    pace = daily_pace(trip)
    if city_start is None or city_end is None or city_start >= city_end:
        return Schedule(pace, [], [], [], Counter())
    days = list(day_windows(trip, city_start, city_end, pace))
    point = anchor if proximity(trip, anchor) is not None else trip
    candidates, restaurants, exclusions = make_candidates(trip, places)
    leaders = sorted((c for c in candidates.values() if c.kind != "nightlife"),
                     key=lambda c: (c.quality.tier, -c.rating.total, c.place["id"]))
    slots = {day.date: [] for day in days}
    anchors = {}
    used_categories, used_types = Counter(), Counter()
    reasons = {day.date: Counter() for day in days}

    holiday_free = any((day.date.month, day.date.day) not in FIXED_HOLIDAYS for day in days)
    # Звідки починається дорога до першого місця дня: від житла чи від центру міста.
    first_origin = "hotel" if point is not trip else "centre"

    def better_home(candidate, index, own_separation):
        """Чи є пізніший день, центр якого помітно ближчий до місця й де воно ще вміщується."""
        if candidate.excursion:
            return False
        for later in days[index + 1:]:
            stops = slots[later.date]
            if not stops or stops[0][0].candidate.excursion or len(stops) >= pace.maximum:
                continue
            separation = proximity(stops[0][0].candidate.place, candidate.place)
            if separation > DAY_RADIUS_KM or (own_separation is not None and separation > own_separation - 1):
                continue
            last = stops[-1][0]
            if find_slot(candidate, later, last.candidate.place, last.end, pace.speed, pace.pause, deadline):
                return True
        return False

    def cluster_bonus(candidate, pool):
        """Цінність найближчих до місця головних об’єктів. Для виїзду беремо типове значення району."""
        if candidate.excursion:
            # Парк розваг, прямо обраний за інтересами, є головною метою такого дня.
            return EXCURSION_CLUSTER + (THEME_PARK_INTEREST if candidate.kind in PARK_TYPES and candidate.rating.interests else 0)
        neighbours = sorted((other.rating.total - CLUSTER_FLOOR for other in pool
                             if other is not candidate and other.place["id"] in candidates and not other.excursion
                             and proximity(candidate.place, other.place) <= CLUSTER_KM), reverse=True)
        return min(CLUSTER_MAX, CLUSTER_WEIGHT * sum(max(0, value) for value in neighbours[:pace.maximum - 1]))

    # Проходимо всі дні для кожного рівня окремо. Нижчий рівень не забирає
    # ні час, ні гроші до перевірки всіх сумісних місць вищого рівня.
    # Спершу кожен день збираємо навколо свого центру. Головні місця, які так не розмістилися,
    # додаємо до днів без обмеження радіуса, щоб не втратити значущі об’єкти.
    # Світові визначні місця (найвищий рівень відомості) розглядаємо раніше за решту головних, щоб близькі,
    # але менш відомі об’єкти не займали їхні дні.
    passes = ((1, DAY_RADIUS_KM, True, True), (1, DAY_RADIUS_KM, False, True), (1, None, False, True),
              (1, DAY_RADIUS_KM, True, False), (1, DAY_RADIUS_KM, False, False), (1, None, False, False),
              (2, DAY_RADIUS_KM, False, False), (3, DAY_RADIUS_KM, False, False))
    if layout is not None:
        # Розклад зафіксовано користувачем: лише розставляємо в часі вказані місця в заданому порядку.
        for day in days:
            fixed = [candidates[place_id] for place_id in layout.get(day.date, ()) if place_id in candidates]
            for slot, rating in retime_candidates(fixed, day, point, pace, deadline):
                slots[day.date].append((slot, rating))
                anchors.setdefault(day.date, slot.candidate)
                candidates.pop(slot.candidate.place["id"], None)
                available -= candidate_price(slot.candidate, trip["currency"])
    for tier, radius, anchors_only, renowned in (passes if layout is None else ()):
        pool = [c for c in leaders if c.quality.tier == tier and (not renowned or fame(c.place) >= RENOWNED_FAME)]
        if not pool:
            continue
        order = range(len(days))
        if tier == 1 and anchors_only:
            # Спершу дні, у які менше головних місць можна відвідати (вихідні, свята), щоб вони не забирали
            # сусідів закритої в цей день пам’ятки, а ця пам’ятка потрапила в день із її районом.
            open_places = [sum(1 for c in pool if (slot := find_slot(c, day, point, day.opening, pace.speed, 0, deadline))
                               and not (slot.holiday_risk and holiday_free)) for day in days]
            order = sorted(order, key=lambda i: (open_places[i], i))
        # Коли головних місць більше, ніж дні можуть вмістити, кожен район отримує окремий центр дня.
        # Інакше близькі місця об’єднуємо, а нові центри обираємо лише за межами радіуса дня.
        spacing = ANCHOR_SPACING_KM if len(pool) > len(days) * pace.maximum else DAY_RADIUS_KM
        for index in order:
            day = days[index]
            booked = slots[day.date]
            blocked = reasons[day.date]
            while len(booked) < (1 if anchors_only else pace.maximum):
                if booked and booked[0][0].candidate.excursion:
                    break
                center = booked[0][0].candidate.place if booked else None
                middle = centroid([slot.candidate.place for slot, _ in booked])
                location = booked[-1][0].candidate.place if booked else point
                pointer = booked[-1][0].end if booked else day.opening
                work = sum(slot.movement + slot.candidate.duration for slot, _ in booked)
                options = []
                for candidate in pool:
                    identifier = candidate.place["id"]
                    if identifier not in candidates or (candidate.excursion and booked):
                        continue
                    if tier == 3 and used_types[candidate.kind] >= 2:
                        continue
                    if not affordable(candidate, trip["currency"], available):
                        blocked["бюджет"] += 1
                        continue
                    separation = proximity(center, candidate.place) if center else None
                    if separation is not None and radius is not None and separation > radius:
                        blocked["за межами району дня"] += 1
                        continue
                    # Місце краще поєднати з пізнішим днем, що вже зосереджений поруч, ніж розкидати район на різні дні.
                    if better_home(candidate, index, separation):
                        blocked["ближчий район іншого дня"] += 1
                        continue
                    slot = find_slot(candidate, day, location, pointer, pace.speed,
                                     pace.pause if booked else 0, deadline)
                    if not slot:
                        blocked["час або години роботи"] += 1
                        continue
                    if (anchors_only and candidate.excursion
                            and sum(bool(stops and stops[0][0].candidate.excursion) for stops in slots.values())
                            >= max(1, len(days) // 3)):
                        blocked["забагато виїзних днів"] += 1
                        continue
                    if (anchors_only and candidate.kind in PARK_TYPES
                            and sum(bool(stops and stops[0][0].candidate.kind in PARK_TYPES) for stops in slots.values())
                            >= max(1, len(days) // 4)):
                        blocked["забагато днів у парках розваг"] += 1
                        continue
                    if anchors_only and any(
                            stops and proximity(stops[0][0].candidate.place, candidate.place) < spacing
                            for stops in slots.values()):
                        blocked["район іншого центру дня"] += 1
                        continue
                    if slot.holiday_risk and holiday_free:
                        blocked["свято без підтверджених годин"] += 1
                        continue
                    if tier == 3 and (slot.movement > min(35, candidate.duration) or slot.wait > 120):
                        blocked["непропорційно довгий переїзд"] += 1
                        continue
                    if not candidate.excursion and work + slot.movement + candidate.duration > pace.effort:
                        blocked["денне навантаження"] += 1
                        continue
                    rating = visit_rating(slot, used_categories, trip, middle)
                    if tier == 3 and rating.total < 3:
                        blocked["недостатня цінність доповнень"] += 1
                        continue
                    # Для головних місць географія розв’язує близькі за балами випадки.
                    priority = 0.85 * candidate.rating.total + 0.15 * rating.total if tier == 1 else rating.total
                    if tier == 1 and not booked:
                        priority += cluster_bonus(candidate, pool)
                    if tier == 1 and middle:
                        # Поруч із уже запланованим районом місце вигідніше, ніж трохи значущіше, але далеке.
                        priority -= NEARNESS_PENALTY * min(proximity(middle, candidate.place), DAY_RADIUS_KM)
                    options.append((-priority, identifier, slot, rating))
                if not options:
                    break
                options.sort(key=lambda item: item[:2])
                _, _, slot, rating = options[0]
                anchors.setdefault(day.date, slot.candidate)
                follow = None
                # Якщо головне місце відкриється пізніше, допускаємо попередню зупинку того ж рівня.
                # Вона не може посунути початок головного відвідування або вичерпати його бюджет.
                if (slot.wait >= 90 and not anchors_only and not slot.candidate.excursion and len(booked) + 1 < pace.maximum):
                    for _, _, earlier, earlier_rating in options[1:]:
                        if (earlier.candidate.excursion or earlier.end >= slot.start
                                or same_complex(slot.candidate, earlier.candidate)):
                            continue
                        after = find_slot(slot.candidate, day, earlier.candidate.place, earlier.end,
                                          pace.speed, pace.pause, deadline)
                        balance = available - candidate_price(earlier.candidate, trip["currency"])
                        if (after and after.start <= slot.start and proximity(earlier.candidate.place, slot.candidate.place) <= 3
                                and affordable(slot.candidate, trip["currency"], balance)
                                and work + earlier.movement + earlier.candidate.duration
                                + after.movement + slot.candidate.duration <= pace.effort):
                            follow = after
                            slot, rating = earlier, earlier_rating
                            break
                for chosen in (slot, follow):
                    if chosen is None or chosen.candidate.place["id"] not in candidates:
                        continue
                    candidate = candidates.pop(chosen.candidate.place["id"])
                    # Прибираємо дублікати лише після вибору доступного відвідування.
                    related = [c for c in candidates.values() if same_complex(candidate, c)]
                    # Першою може бути обрана складова, а не сам парк.
                    parks = [c for c in related if c.kind in PARK_TYPES] if candidate.kind in PARK_TYPES else []
                    duplicate_ids = {c.place["id"] for c in related}
                    for other_id, other in list(candidates.items()):
                        if other_id in duplicate_ids or (other.kind in PARK_TYPES and any(
                                same_complex(park, other) for park in parks)):
                            del candidates[other_id]
                            exclusions["частина того самого комплексу"] += 1
                    restaurants = [r for r in restaurants if not same_complex(candidate, r)]
                    if chosen is follow:
                        rating = visit_rating(chosen, used_categories, trip, center or slot.candidate.place)
                    booked.append((chosen, rating))
                    used_categories[candidate.category] += 1
                    used_types[candidate.kind] += 1
                    available -= candidate_price(candidate, trip["currency"])

    if layout is None:
        for day in days:
            slots[day.date] = evening_last(slots[day.date], day, point, pace, deadline, holiday_free)
    def arrange(booked, day):
        ordered = retime(booked, day, point, pace, deadline, holiday_free)
        return evening_last(ordered, day, point, pace, deadline, holiday_free) if ordered else None

    if layout is None:
        order_days_by_popularity(days, slots, anchors, reasons, arrange)
    visits, summaries, meals = [], [], set()
    for day in days:
        booked = slots[day.date]
        primary = anchors.get(day.date)
        day_visits = [make_visit(day, order, slot, rating, trip, slot.candidate is primary, first_origin)
                      for order, (slot, rating) in enumerate(booked, 1)]
        excursion = booked and booked[0][0].candidate.excursion
        if excursion:
            reason = "Окремий день з урахуванням дороги назад і відпочинку."
        elif len(booked) >= pace.maximum:
            reason = "Досягнуто денного ліміту відвідувань."
        else:
            reasons_today = ", ".join(key for key, _ in reasons[day.date].most_common(2))
            reason = "Залишено вільний час. " + (reasons_today or "Інших якісних доповнень немає.")
        if not booked:
            day = replace(day, lunch=None)
        last = booked[-1][0] if booked else None
        finish = last.end + timedelta(minutes=last.return_minutes) if last else day.opening
        elapsed = int((finish - day.opening).total_seconds() // 60)
        work = sum(slot.movement + slot.candidate.duration + slot.return_minutes for slot, _ in booked)
        meal = None if excursion else lunch_location(day, restaurants, day_visits, meals)
        summaries.append(DaySummary(day, primary.place["name"] if primary else None,
                                    reason, elapsed, work, meal))
        visits.extend(day_visits)
    remaining = [c for c in (*candidates.values(), *restaurants)
                 if not c.excursion and affordable(c, trip["currency"], available)]
    summaries = list(evening_suggestions(summaries, visits, remaining, trip, pace, point, meals, deadline))
    return Schedule(pace, visits, summaries, leaders[:8], exclusions)
