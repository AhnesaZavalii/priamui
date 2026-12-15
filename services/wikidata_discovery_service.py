"""Додаткове джерело значущих туристичних місць: Wikidata Query Service (SPARQL).

Geoapify дає широку вибірку, але її ліміти заповнюються другорядними об’єктами.
Тут кожна тематична група шукає лише сутності потрібних класів Wikidata поблизу
міста й сортує їх за кількістю sitelinks. Назви конкретних пам’яток у коді не
використовуються, тому пошук працює для будь-якого міста.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile

from services.overpass_service import Place, qid, valid_coordinates
from services.tourism_http import SourceError, clean_text, web_url


ENDPOINT = "https://query.wikidata.org/sparql"
# Тайм-аут WDQS на сервері — 60 с. Власний запит чекає трохи менше.
QUERY_TIMEOUT = (5, 50)
PAUSE_BETWEEN_QUERIES = 1.0
# Змінюйте при зміні тексту запитів, щоб старий кеш не вважався актуальним.
QUERY_VERSION = 2
CACHE_TTL = timedelta(days=7)

# Класи Wikidata. Значення взято з відомих сторінок класів. Реальним запитом до WDQS
# вони ще не перевірялися, тому кожен клас описано окремо й легко змінюється тут.
CLASSES = {
    "tourist_attraction": "Q570116",
    "landmark": "Q2319498",
    "tower": "Q12518",
    "monument": "Q4989906",
    "architectural_structure": "Q811979",
    "museum": "Q33506",
    "palace": "Q16560",
    "official_residence": "Q481289",
    "castle": "Q23413",
    "cathedral": "Q2977",
    "basilica": "Q163687",
    "park": "Q22698",
    "garden": "Q1107656",
    "amusement_park": "Q194195",
    "theme_park": "Q2416723",
    "zoo": "Q43501",
    "aquarium": "Q2281788",
    "neighborhood": "Q123705",
    "street": "Q79007",
}
# Властивості: P31 «є примірником», P279 «підклас», P625 координати, P131 адміністративна
# належність, P17 країна, P297 ISO-код країни, P1435 охоронний статус спадщини.


@dataclass(frozen=True)
class Branch:
    # Підказка типу, класи (разом із підкласами) й мінімум sitelinks для цієї гілки.
    hint: str
    classes: tuple[str, ...]
    min_sitelinks: int
    heritage_only: bool = False


@dataclass(frozen=True)
class Group:
    name: str
    label: str
    branches: tuple[Branch, ...]
    limit: int
    nearby: bool = False


def classes(*names):
    return tuple(CLASSES[name] for name in names)


GROUPS = (
    Group("landmarks", "головні пам’ятки й символи", (
        Branch("landmark", classes("tourist_attraction", "landmark", "tower", "monument"), 25),
    ), 40),
    Group("heritage", "споруди зі статусом спадщини", (
        Branch("building", classes("architectural_structure"), 30, heritage_only=True),
    ), 30),
    Group("museums", "музеї", (Branch("museum", classes("museum"), 12),), 25),
    Group("palaces", "палаци й замки", (Branch("palace", classes("palace", "castle"), 8),), 25),
    Group("cathedrals", "собори й базиліки", (Branch("cathedral", classes("cathedral", "basilica"), 8),), 20),
    Group("parks", "парки й сади", (Branch("park", classes("park", "garden"), 12),), 25),
    Group("entertainment", "тематичні парки, зоопарки, океанаріуми", (
        Branch("amusement", classes("amusement_park", "theme_park"), 1),
        Branch("zoo", classes("zoo", "aquarium"), 1),
    ), 30),
    Group("urban", "історичні райони й вулиці", (
        Branch("district", classes("neighborhood"), 40),
        Branch("street", classes("street"), 40),
    ), 20),
    # Виїзні групи шукають у великому радіусі, але лише масштабні об’єкти.
    Group("nearby_entertainment", "розваги поблизу міста", (
        Branch("amusement", classes("amusement_park", "theme_park"), 1),
        Branch("zoo", classes("zoo", "aquarium"), 1),
    ), 25, nearby=True),
    Group("nearby_sights", "палаци, музеї й пам’ятки поблизу міста", (
        Branch("palace", classes("palace", "castle"), 10),
        Branch("museum", classes("museum"), 25),
        Branch("landmark", classes("tourist_attraction", "landmark"), 40),
    ), 25, nearby=True),
)
HINT_CATEGORIES = {
    "landmark": {1}, "building": {1, 2}, "museum": {3}, "palace": {1, 2}, "cathedral": {1, 2},
    "park": {4}, "amusement": {6}, "zoo": {6}, "district": {1, 2}, "street": {1, 2},
}
# Якщо сутність потрапила у кілька гілок, тип обираємо за цим порядком.
HINT_ORDER = ("amusement", "zoo", "palace", "cathedral", "museum", "park", "landmark",
              "district", "street", "building")
QID_URI = re.compile(r"^https?://www\.wikidata\.org/entity/(Q[1-9][0-9]{0,15})$")
POINT = re.compile(r"^Point\((-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?) "
                   r"(-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)\)$")
LEVELS = (1, 2, 3, 4)


def label_part(variable, entity, language):
    return (f'OPTIONAL {{ {entity} rdfs:label {variable} '
            f'FILTER(LANG({variable}) = "{language}") }}')


def admin_part():
    # Четвертий рівень потрібен, коли між округом і містом є ще одна адміністративна одиниця.
    def labels(level):
        return (f"OPTIONAL {{ ?a{level} wdt:P1566 ?a{level}geo . }} "
                + label_part(f"?a{level}uk", f"?a{level}", "uk")
                + label_part(f"?a{level}en", f"?a{level}", "en"))
    return ("OPTIONAL { ?item wdt:P131 ?a1 . " + labels(1)
            + "OPTIONAL { ?a1 wdt:P131 ?a2 . " + labels(2)
            + "OPTIONAL { ?a2 wdt:P131 ?a3 . " + labels(3)
            + "OPTIONAL { ?a3 wdt:P131/wdt:P1566 ?a4geo . } } } }")


def branch_text(branch, *, direct=False):
    for identifier in branch.classes:
        if not qid(identifier):
            raise ValueError("Некоректний клас Wikidata.")
    values = " ".join(f"wd:{identifier}" for identifier in branch.classes)
    heritage = "?item wdt:P1435 ?designation . " if branch.heritage_only else ""
    path = "wdt:P31" if direct else "wdt:P31/wdt:P279*"
    return (f"{{ VALUES ?class {{ {values} }} ?item {path} ?class . {heritage}"
            f"?item wikibase:sitelinks ?sitelinks . FILTER(?sitelinks >= {int(branch.min_sitelinks)}) "
            f'BIND("{branch.hint}" AS ?hint) }}')


def build_query(group, latitude, longitude, radius_m):
    """Невеликий запит однієї групи. Внутрішній підзапит обмежує кількість сутностей."""
    if not valid_coordinates(latitude, longitude) or type(radius_m) is not int or not 100 <= radius_m <= 50_000:
        raise ValueError("Некоректні координати або радіус WDQS.")
    # Для обох груп розваг використовуємо прямі класи без рекурсії P279.
    union = " UNION ".join(branch_text(branch, direct=group.name in ("entertainment", "nearby_entertainment"))
                           for branch in group.branches)
    return (
        "PREFIX geo: <http://www.opengis.net/ont/geosparql#>\n"
        "SELECT ?item ?coord ?sitelinks ?hint ?uk ?en ?enwiki ?site ?country ?heritage "
        "?a1uk ?a1en ?a1geo ?a2uk ?a2en ?a2geo ?a3uk ?a3en ?a3geo ?a4geo ?ended ?residence WHERE {\n"
        "  { SELECT DISTINCT ?item ?coord ?sitelinks ?hint WHERE {\n"
        "      SERVICE wikibase:around { ?item wdt:P625 ?coord .\n"
        f'        bd:serviceParam wikibase:center "Point({longitude:.6f} {latitude:.6f})"^^geo:wktLiteral .\n'
        f'        bd:serviceParam wikibase:radius "{radius_m / 1000:.1f}" . }}\n'
        f"      {union}\n"
        f"    }} ORDER BY DESC(?sitelinks) LIMIT {int(group.limit)} }}\n"
        f"  {label_part('?uk', '?item', 'uk')} {label_part('?en', '?item', 'en')}\n"
        "  OPTIONAL { ?enwiki schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> . }\n"
        "  OPTIONAL { ?item wdt:P856 ?site . }\n"
        "  OPTIONAL { ?item wdt:P17 ?state . ?state wdt:P297 ?country . }\n"
        "  BIND(EXISTS { ?item wdt:P1435 ?any } AS ?heritage)\n"
        "  BIND(EXISTS { ?item wdt:P576|wdt:P3999 ?end . FILTER(?end <= NOW()) } AS ?ended)\n"
        f"  BIND(EXISTS {{ ?item wdt:P31 wd:{CLASSES['official_residence']} }} AS ?residence)\n"
        f"  {admin_part()}\n"
        "}"
    )


@dataclass
class Candidate:
    qid: str
    latitude: float
    longitude: float
    sitelinks: int
    hints: set = field(default_factory=set)
    group: str = ""
    nearby: bool = False
    name_uk: str | None = None
    name_en: str | None = None
    wikipedia: str | None = None
    website: str | None = None
    countries: set = field(default_factory=set)
    heritage: bool = False
    # Імена адміністративних одиниць за рівнями: від найточнішої до загальнішої.
    admin: list = field(default_factory=lambda: [set() for _ in LEVELS])
    admin_ids: list = field(default_factory=lambda: [set() for _ in LEVELS])
    ended: bool = False
    residence: bool = False

    def hint(self):
        return next((hint for hint in HINT_ORDER if hint in self.hints), "landmark")

    def to_dict(self):
        return {"qid": self.qid, "lat": self.latitude, "lon": self.longitude, "sitelinks": self.sitelinks,
                "hints": sorted(self.hints), "group": self.group, "nearby": self.nearby,
                "uk": self.name_uk, "en": self.name_en, "wikipedia": self.wikipedia,
                "website": self.website, "countries": sorted(self.countries), "heritage": self.heritage,
                "admin": [sorted(level) for level in self.admin],
                "admin_ids": [sorted(level) for level in self.admin_ids],
                "ended": self.ended, "residence": self.residence}

    @classmethod
    def from_dict(cls, data):
        identifier = qid(data["qid"])
        if not identifier or not valid_coordinates(data["lat"], data["lon"]) or type(data["sitelinks"]) is not int:
            raise ValueError("Некоректний запис кешу WDQS.")
        # Зберігаємо актуальні відповіді попереднього формату з трьома рівнями.
        def levels(key):
            values = [set(level) for level in data[key]][:len(LEVELS)]
            return values + [set() for _ in range(len(LEVELS) - len(values))]
        return cls(identifier, data["lat"], data["lon"], data["sitelinks"], set(data["hints"]), data["group"],
                   bool(data["nearby"]), data["uk"], data["en"], data["wikipedia"], data["website"],
                   set(data["countries"]), bool(data["heritage"]), levels("admin"),
                   levels("admin_ids"), data["ended"], data["residence"])


def binding(row, key):
    cell = row.get(key)
    value = cell.get("value") if isinstance(cell, dict) else None
    return value if isinstance(value, str) else None


def parse_response(data, group):
    """Перетворює відповідь WDQS на кандидатів. Неповна структура є помилкою, а не порожнім пошуком."""
    results = data.get("results") if isinstance(data, dict) else None
    rows = results.get("bindings") if isinstance(results, dict) else None
    if not isinstance(rows, list):
        raise SourceError("WDQS не повернув таблицю результатів.")
    candidates, rejected = {}, []
    for row in rows:
        if not isinstance(row, dict):
            raise SourceError("WDQS повернув некоректний рядок результатів.")
        matched = QID_URI.match(binding(row, "item") or "")
        point = POINT.match(binding(row, "coord") or "")
        links = binding(row, "sitelinks") or ""
        if not matched or not point or not links.isdigit():
            rejected.append((binding(row, "item"), "некоректний рядок відповіді"))
            continue
        longitude, latitude = float(point[1]), float(point[2])
        if not valid_coordinates(latitude, longitude):
            rejected.append((matched[1], "некоректні координати"))
            continue
        item = candidates.get(matched[1])
        if item is None:
            item = candidates[matched[1]] = Candidate(
                matched[1], latitude, longitude, int(links), group=group.name, nearby=group.nearby,
                name_uk=clean_text(binding(row, "uk"), 255), name_en=clean_text(binding(row, "en"), 255),
                wikipedia=web_url(binding(row, "enwiki"), {"en.wikipedia.org"}),
                website=web_url(binding(row, "site")))
        hint = binding(row, "hint")
        if hint in HINT_CATEGORIES:
            item.hints.add(hint)
        country = binding(row, "country")
        if country and re.fullmatch(r"[A-Za-z]{2}", country):
            item.countries.add(country.lower())
        item.heritage = item.heritage or binding(row, "heritage") == "true"
        item.ended |= binding(row, "ended") in ("true", "1")
        item.residence |= binding(row, "residence") in ("true", "1")
        for index, level in enumerate(LEVELS):
            geonames_id = binding(row, f"a{level}geo")
            if geonames_id and re.fullmatch(r"[1-9][0-9]{0,17}", geonames_id):
                item.admin_ids[index].add(int(geonames_id))
            for language in ("uk", "en"):
                name = clean_text(binding(row, f"a{level}{language}"), 150)
                if name:
                    item.admin[index].add(name)
    return list(candidates.values()), rejected


def candidate_place(candidate, now):
    """Створює Place. Рівень значущості пізніше визначає place_quality."""
    name = candidate.name_uk or candidate.name_en
    if not name:
        return None
    hint = candidate.hint()
    metadata = {
        "wd_type": hint, "wd_group": candidate.group, "sitelinks": candidate.sitelinks,
        "heritage": candidate.heritage, "importance": 0, "notable_visits": False,
        "countries": sorted(candidate.countries),
        "country": next(iter(candidate.countries)) if len(candidate.countries) == 1 else None,
        "admin_levels": [sorted(level) for level in candidate.admin],
        "admin_geonames_ids": [sorted(level) for level in candidate.admin_ids],
        "ended": candidate.ended, "official_residence": candidate.residence,
        "alt_names": sorted({candidate.name_uk, candidate.name_en} - {None, name}),
        "regional_search": candidate.nearby,
    }
    relevance = 1 + 2 * bool(candidate.wikipedia) + 4 * candidate.heritage + min(4, candidate.sitelinks // 25)
    return Place(
        f"wd:{candidate.qid}", None, name, candidate.latitude, candidate.longitude,
        set(HINT_CATEGORIES[hint]), website_url=candidate.website, wikidata_id=candidate.qid,
        wikipedia=candidate.wikipedia, discovery_source="wikidata", name_uk=bool(candidate.name_uk),
        relevance=relevance, tourism_metadata=metadata, updated_at=now)


class DiscoveryCache:
    """Файловий кеш відповідей WDQS окремо для кожної групи. Не залежить від PostgreSQL."""

    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, latitude, longitude):
        return self.directory / f"{latitude:.3f}_{longitude:.3f}.json"

    def read(self, latitude, longitude):
        try:
            data = json.loads(self.path(latitude, longitude).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def key(group, radius_m):
        return f"{QUERY_VERSION}:{group.name}:{radius_m}"

    def get(self, latitude, longitude, group, radius_m):
        entry = self.read(latitude, longitude).get(self.key(group, radius_m))
        try:
            fetched = datetime.fromisoformat(entry["fetched_at"])
            rows = [Candidate.from_dict(item) for item in entry["rows"]]
        except (TypeError, KeyError, ValueError):
            return None
        return fetched, rows

    def put(self, latitude, longitude, group, radius_m, rows, now):
        data = self.read(latitude, longitude)
        data[self.key(group, radius_m)] = {"fetched_at": now.isoformat(),
                                           "rows": [row.to_dict() for row in rows]}
        self.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.directory,
                                         suffix=".tmp", delete=False) as handle:
            json.dump(data, handle, ensure_ascii=False)
        Path(handle.name).replace(self.path(latitude, longitude))

    def is_fresh(self, latitude, longitude, radius_m, nearby_radius_m, now, groups=GROUPS):
        for group in groups:
            size = nearby_radius_m if group.nearby else radius_m
            if group.nearby and not nearby_radius_m:
                continue
            entry = self.get(latitude, longitude, group, size)
            if entry is None or not now - CACHE_TTL <= entry[0] <= now:
                return False
        return True


@dataclass
class DiscoveryResult:
    candidates: list = field(default_factory=list)
    group_counts: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    cached_groups: list = field(default_factory=list)
    stale_groups: list = field(default_factory=list)
    failed_groups: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    queries: int = 0

    @property
    def complete(self):
        return not self.failed_groups and not self.stale_groups


def discover(http, latitude, longitude, *, radius, nearby_radius, cache, now, refresh=False, groups=GROUPS):
    """Спочатку перевіряє виїзні групи. Після блокування читає лише кеш."""
    result = DiscoveryResult()
    found = {}
    blocked = False
    for group in sorted(groups, key=lambda item: not item.nearby):
        if group.nearby and not nearby_radius:
            continue
        size = nearby_radius if group.nearby else radius
        saved = cache.get(latitude, longitude, group, size) if cache else None
        fresh = saved is not None and now - CACHE_TTL <= saved[0] <= now
        rows = None
        if fresh and not refresh:
            rows = saved[1]
            result.cached_groups.append(group.name)
        elif not blocked:
            try:
                if http.remaining_requests <= 0:
                    raise SourceError(f"Досягнуто ліміту {http.limit} HTTP-запитів.")
                if result.queries:
                    http.pause(PAUSE_BETWEEN_QUERIES)
                result.queries += 1
                timeout = (5, 20) if group.name == "entertainment" else QUERY_TIMEOUT
                data = http.json("GET", ENDPOINT, retry=False, timeout=timeout, params={
                    "query": build_query(group, latitude, longitude, size), "format": "json"})
                rows, rejected = parse_response(data, group)
                result.rejected.extend(rejected)
                if cache:
                    cache.put(latitude, longitude, group, size, rows, now)
            except SourceError as error:
                message = f"{group.label}: {error}"
                previous = result.errors.get("WDQS")
                result.errors["WDQS"] = f"{previous}; {message}" if previous else message
                # Тимчасовий збій однієї групи не скасовує незалежні запити.
                blocked = error.status == 429 or not (error.network or error.status in (502, 503, 504))
        if rows is None:
            result.failed_groups.append(group.name)
            # Попередні збережені дані кращі за порожній результат, але повнотою не вважаються.
            if saved is not None:
                rows = saved[1]
                result.stale_groups.append(group.name)
                result.failed_groups.remove(group.name)
        if rows is None:
            continue
        result.group_counts[group.name] = len(rows)
        for item in rows:
            known = found.get(item.qid)
            if known is None:
                found[item.qid] = item
            else:
                known.hints |= item.hints
                known.countries |= item.countries
                known.heritage = known.heritage or item.heritage
                known.ended |= item.ended
                known.residence |= item.residence
                known.sitelinks = max(known.sitelinks, item.sitelinks)
                known.name_uk = known.name_uk or item.name_uk
                known.name_en = known.name_en or item.name_en
                known.wikipedia = known.wikipedia or item.wikipedia
                known.nearby = known.nearby and item.nearby
                for level, names in zip(known.admin, item.admin):
                    level |= names
                for level, ids in zip(known.admin_ids, item.admin_ids):
                    level |= ids
    result.candidates = sorted(found.values(), key=lambda item: (-item.sitelinks, item.qid))
    return result


def discovered_places(result, now=None):
    now = now or datetime.now(timezone.utc)
    places = []
    for item in result.candidates:
        place = candidate_place(item, now)
        if place is None:
            result.rejected.append((item.qid, "немає української чи англійської назви"))
        else:
            places.append(place)
    return places
