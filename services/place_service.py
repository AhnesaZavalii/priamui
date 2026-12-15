from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from math import asin, cos, radians, sin, sqrt
from types import SimpleNamespace
from unicodedata import normalize

from services.geoapify_service import DEFAULT_RADIUS, GeoapifyError, fetch_places as fetch_geoapify
from services.overpass_service import DEFAULT_ENDPOINTS, fetch_places as fetch_overpass
from services.pageviews_service import english_article, fetch_views, needs_views
from services.place_quality import NON_TOURIST_TYPES, assess, enrichment_potential, place_type, same_family
from services.tourism_http import SourceError
from services.wikidata_discovery_service import discover as discover_wikidata, discovered_places
from services.wikidata_service import BATCH_SIZE, MAX_IMAGE_OPTIONS, ImageDiagnostics, fetch_entities, fetch_images
from services.wikipedia_service import BATCH_SIZE as WIKIPEDIA_BATCH, article_url, fetch_pages, tidy_summary


DISCOVERY_TTL = timedelta(days=7)
MAX_ENTITIES = 80
DEFAULT_CANDIDATES = 30
MAX_CANDIDATES = 40
MERGE_DISTANCE_METERS = 150
# Координати Wikidata та OSM для великих об’єктів можуть відрізнятися, але QID залишається надійною ознакою.
QID_MERGE_DISTANCE_METERS = 2000
# Збіг лише за назвою без QID потребує близьких координат і сумісного типу.
NAME_MERGE_DISTANCE_METERS = 400
OPTIONAL_FIELDS = (
    "description", "address", "opening_hours", "fee", "website_url", "wikidata_id", "wikipedia",
    "image_url", "image_license", "image_attribution", "popularity_views", "popularity_updated_at",
)


@dataclass
class ImportReport:
    places: list = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    errors: dict = field(default_factory=dict)
    requests: int = 0
    cached: bool = False
    requests_by_service: dict = field(default_factory=dict)
    images: ImageDiagnostics = field(default_factory=ImageDiagnostics)
    pageviews_status: dict[str, str] = field(default_factory=dict)
    interests: frozenset[int] = field(default_factory=frozenset)
    now: datetime | None = None
    searched: bool = False
    # Діагностика додаткового джерела Wikidata Query Service.
    wikidata: object | None = None
    wikidata_new: int = 0
    wikidata_matched: int = 0
    rejected: list = field(default_factory=list)

    def changed(self):
        return [p for p in self.places if p.assessed_at is None or self.now in (
            p.updated_at, p.wikidata_checked_at, p.pageviews_checked_at, p.photo_checked_at, p.popularity_updated_at
        ) or p.tourism_metadata.get("summary_checked_at") == self.now.isoformat()
            or needs_views(p.assessed_at, self.now)]


def distance_metres(first, second):
    lat1, lat2 = radians(first.latitude), radians(second.latitude)
    delta_lon = radians(first.longitude - second.longitude)
    a = sin((lat1 - lat2) / 2)**2 + cos(lat1) * cos(lat2) * sin(delta_lon / 2)**2
    return 12_742_000 * asin(sqrt(min(1, a)))


def normalized_name(name):
    return "".join(c for c in normalize("NFKD", name or "").casefold() if c.isalnum())


def assign_locations(places, city, localities, radius, nearby_radius, counts):
    # Назва міста з адреси і країна обов’язкові. Найближча точка не доводить належності.
    names = defaultdict(list)
    for row in localities:
        for alias in {normalized_name(row["name"]), normalized_name(row["international_name"])} - {""}:
            names[alias].append(row)
    center = SimpleNamespace(**city)
    verified = []
    for place in places:
        meta = place.tourism_metadata
        distance = distance_metres(center, place)
        limit = nearby_radius if meta.get("regional_search") else radius
        matches = [row for row in names[normalized_name(meta.get("city"))]
                   if distance_metres(SimpleNamespace(**row), place) <= 20000]
        if (distance > limit or meta.get("country") != city["country_code"].lower() or len(matches) != 1):
            counts["unverified_city"] += 1
            counts["skipped"] += 1
            continue
        place.city_id = matches[0]["id"]
        if place.city_id != city["id"]:
            if not meta.get("regional_search") or distance > nearby_radius:
                counts["skipped"] += 1
                continue
            place.distance_m = round(distance)
        verified.append(place)
    return verified


def place_names(place):
    meta = place.tourism_metadata
    return {normalized_name(value) for value in (place.name, *meta.get("alt_names", ())) if value} - {""}


def matching_place(place, exact, by_qid, by_name=None):
    if place.external_id in exact:
        return exact[place.external_id]
    if place.wikidata_id:
        # Різні QID ніколи не об’єднуються лише через близькі координати.
        close = []
        for candidate in by_qid.get(place.wikidata_id, ()):
            limit = (QID_MERGE_DISTANCE_METERS
                     if "wikidata" in (place.discovery_source, candidate.discovery_source)
                     else MERGE_DISTANCE_METERS)
            if distance_metres(place, candidate) <= limit:
                close.append(candidate)
        if len(close) == 1:
            return close[0]
        if by_name is not None and place.discovery_source == "wikidata" and not close:
            # Запис без QID: потрібні однакова назва, близькі координати й сумісний тип.
            kind = place_type(place)
            similar = {id(c): c for name in place_names(place) for c in by_name.get(name, ())
                       if not c.wikidata_id and same_family(kind, place_type(c))
                       and distance_metres(place, c) <= NAME_MERGE_DISTANCE_METERS}
            if len(similar) == 1:
                return next(iter(similar.values()))
    return None


def place_indexes(places):
    by_qid = defaultdict(list)
    exact = {}
    for place in places:
        exact[place.external_id] = place
        if place.wikidata_id:
            by_qid[place.wikidata_id].append(place)
    return exact, by_qid


def name_index(places, index=None):
    index = defaultdict(list) if index is None else index
    for place in places:
        if not place.wikidata_id:
            for name in place_names(place):
                index[name].append(place)
    return index


def locality_for(place, names, geonames, destination_id=None):
    """На кожному рівні P131 спочатку перевіряємо точний GeoNames ID, потім назви."""
    levels = place.tourism_metadata.get("admin_levels", ())
    identifiers = place.tourism_metadata.get("admin_geonames_ids", ())
    if not any(levels) and not any(identifiers):
        return None, "немає адміністративної належності у Wikidata"
    first_match = None
    for index in range(max(len(levels), len(identifiers))):
        ids = identifiers[index] if index < len(identifiers) else ()
        rows = [geonames[key] for key in ids if key in geonames]
        if not rows and index < len(levels):
            rows = [row for name in levels[index] for row in names.get(normalized_name(name), ())]
        distances = {row["id"]: (distance_metres(SimpleNamespace(**row), place), row) for row in rows}
        matches = sorted((d, key) for key, (d, _) in distances.items() if d <= 20000)
        if not matches:
            continue
        nearest, key = matches[0]
        # Район може мати власний GeoNames ID. Перевіряємо також батьківське місто в P131.
        if index > 0 and len(matches) == 1 and key == destination_id:
            return distances[key][1], None
        if first_match is not None:
            continue
        # Не вибираємо просто найближче місто. Потрібен адміністративний збіг і чіткий відрив.
        if len(matches) == 1 or (nearest <= 2000 and matches[1][0] >= max(nearest * 2, nearest + 500)):
            first_match = distances[key][1], None
        else:
            first_match = None, "неоднозначний населений пункт: " + ", ".join(str(k) for _, k in matches)
    return first_match or (None, "населений пункт не знайдено у довіднику GeoNames")


def district_key(meta, index):
    """Зіставляємо перекриття двох ланцюжків P131 у старому трирівневому кеші."""
    ids = meta.get("admin_geonames_ids", ())
    levels = meta.get("admin_levels", ())
    if index < len(ids) and len(ids[index]) == 1 and index + 1 < len(levels):
        parent = tuple(sorted(normalized_name(name) for name in levels[index + 1]))
        if parent:
            return ids[index][0], parent
    return None


def assign_wikidata_locations(places, city, localities, radius, nearby_radius, counts, rejected):
    # Довідник обмежено країною напрямку. P1566 прив’язаний до конкретного рівня P131.
    names = defaultdict(list)
    geonames = {}
    for row in localities:
        if row.get("geonames_id"):
            geonames[row["geonames_id"]] = row
        for alias in {normalized_name(row["name"]), normalized_name(row["international_name"])} - {""}:
            names[alias].append(row)
    center = SimpleNamespace(**city)
    # Округ → проміжна одиниця → місто доповнює квартал → той самий округ → та сама одиниця.
    districts = set()
    for place in places:
        meta = place.tourism_metadata
        key = district_key(meta, 0)
        if not key or city["country_code"].lower() not in meta.get("countries", ()):
            continue
        ids = meta["admin_geonames_ids"]
        if (len(ids) > 2 and distance_metres(center, place) <= radius
                and {geonames[i]["id"] for i in ids[2] if i in geonames} == {city["id"]}):
            districts.add(key)
    verified = []
    for place in places:
        meta = place.tourism_metadata
        distance = distance_metres(center, place)
        limit = nearby_radius if meta.get("regional_search") else radius
        row, reason = None, None
        if city["country_code"].lower() not in meta.get("countries", ()):
            reason = "країна не збігається або не вказана"
        elif distance > limit:
            reason = "поза радіусом пошуку"
        elif distance <= radius and district_key(meta, 1) in districts and not any(meta["admin_geonames_ids"][3:]):
            row = city
        else:
            destination_id = city["id"] if distance <= radius else None
            row, reason = locality_for(place, names, geonames, destination_id)
        if row is not None and row["id"] != city["id"] and not (meta.get("regional_search") and distance <= nearby_radius):
            row, reason = None, "інший населений пункт поза режимом виїздів"
        if row is None:
            counts["wikidata_rejected"] += 1
            rejected.append((place.name, place.wikidata_id, reason))
            continue
        place.city_id = row["id"]
        place.distance_m = round(distance) if place.city_id != city["id"] else None
        meta["city"] = row["name"]
        verified.append(place)
    return verified


def discovery_is_fresh(cached, now):
    return any(place.updated_at and place.updated_at >= now - DISCOVERY_TTL for place in cached)


def significance(place):
    landmarks = len(place.categories & {1, 2, 3, 4, 6, 8, 9})
    return (-place.relevance, -int(bool(english_article(place.wikipedia))), -int(bool(place.wikidata_id)),
            -landmarks, -len(place.categories), place.external_id)


def has_photo(place):
    return bool(place.image_url and place.image_license and place.image_attribution)


def route_rank(place, interests=(), now=None):
    quality = assess(place, now)
    score = quality.score + 8 * bool(place.categories.intersection(interests))
    # Відбір на збагачення повинен давати шанс нерозкритому QID, а не винагороджувати вже заповнені картки.
    if (quality.kind in {"restaurant", "shop", "nightlife"} | NON_TOURIST_TYPES
            and not place.categories.intersection(interests)):
        score -= 15
    score += min(8, place.relevance)
    return (quality.tier is None, -score, -place.relevance, place.external_id)


def merge_metadata(old, new):
    merged = {**old, **{k: v for k, v in new.items() if v is not None}}
    # Підтверджена ознака одного джерела не втрачається через відсутність її в іншому.
    for key in ("heritage", "notable_visits", "ended", "official_residence", "government_use"):
        if key in old or key in new:
            merged[key] = bool(old.get(key)) or bool(new.get(key))
    if "importance" in old or "importance" in new:
        merged["importance"] = max(old.get("importance") or 0, new.get("importance") or 0)
    if old.get("tags") or new.get("tags"):
        merged["tags"] = {**old.get("tags", {}), **new.get("tags", {})}
    if old.get("categories") or new.get("categories"):
        merged["categories"] = sorted(set(old.get("categories", ())) | set(new.get("categories", ())))
    return merged


def merge_discovery(discovered, cached, now, counts):
    old_exact, old_qids = place_indexes(cached)
    old_names = name_index(cached)
    exact, by_qid = place_indexes([])
    names = defaultdict(list)
    # Спочатку записи Geoapify з OSM-ідентичністю, потім Wikidata: наявні ідентифікатори не змінюються.
    order = lambda item: (item.discovery_source == "wikidata", item.osm_type is None, significance(item))
    for place in sorted(discovered, key=order):
        previous = matching_place(place, old_exact, old_qids, old_names)
        if previous is not None:
            if previous.city_id and place.city_id and previous.city_id != place.city_id:
                counts["city_conflict"] += 1
                continue
            place.city_id = previous.city_id or place.city_id
            place.distance_m = previous.distance_m if previous.distance_m is not None else place.distance_m
            place.tourism_metadata = merge_metadata(previous.tourism_metadata, place.tourism_metadata)
            place.wikidata_checked_at = previous.wikidata_checked_at
            place.photo_checked_at = previous.photo_checked_at
            place.pageviews_checked_at = previous.pageviews_checked_at
            if place.external_id != previous.external_id:
                counts["duplicates"] += 1
                place.external_id, place.osm_type = previous.external_id, previous.osm_type
                place.latitude, place.longitude = previous.latitude, previous.longitude
            place.categories.update(previous.categories)
            if not place.name_uk and (previous.wikidata_id or place.discovery_source == "geoapify"):
                place.name = previous.name
                place.name_uk = previous.name_uk
            if english_article(previous.wikipedia) and not english_article(place.wikipedia):
                place.wikipedia = previous.wikipedia
            if not place.description:
                place.description_language = previous.description_language
            for key in OPTIONAL_FIELDS:
                if getattr(place, key) is None:
                    setattr(place, key, getattr(previous, key))
        duplicate = matching_place(place, exact, by_qid, names)
        if place.discovery_source == "wikidata":
            counts["wikidata_matched" if previous or duplicate else "wikidata_new"] += 1
        if duplicate is not None:
            counts["duplicates"] += 1
            if place.discovery_source == "wikidata":
                if place.wikidata_id and not duplicate.wikidata_id:
                    duplicate.wikidata_id = place.wikidata_id
                    by_qid[duplicate.wikidata_id].append(duplicate)
            duplicate.categories.update(place.categories)
            duplicate.tourism_metadata = merge_metadata(place.tourism_metadata, duplicate.tourism_metadata)
            duplicate.relevance = max(duplicate.relevance, place.relevance)
            if place.name_uk and not duplicate.name_uk:
                duplicate.name = place.name
                duplicate.name_uk = True
            for key in OPTIONAL_FIELDS:
                if getattr(duplicate, key) is None:
                    setattr(duplicate, key, getattr(place, key))
            continue
        place.updated_at = now
        exact[place.external_id] = place
        if place.wikidata_id:
            by_qid[place.wikidata_id].append(place)
        name_index([place], names)
    return list(exact.values())


def batch_lookup(http, values, lookup, source, errors):
    result = {}
    for index in range(0, len(values), BATCH_SIZE):
        try:
            result.update(lookup(http, values[index:index + BATCH_SIZE]))
        except SourceError as error:
            errors[source] = str(error)
            break
    return result


METADATA_TTL = timedelta(days=30)


def due(stamp, now):
    return not stamp or not now - METADATA_TTL <= stamp <= now


def needs_status_check(place):
    # Старі перевірки Wikidata не включали ознаки закриття, призначення та зв’язки комплексу.
    meta = place.tourism_metadata
    return (not meta.get("status_checked") and not meta.get("ended")
            and (meta.get("wd_type") in ("amusement", "palace") or place_type(place) in ("amusement", "palace")))


def summary_due(place, now):
    """Стаття є, а опис і зображення з Вікіпедії ще не перевірялися (або перевірка застаріла)."""
    if not english_article(place.wikipedia) or place.tourism_metadata.get("ended"):
        return False
    try:
        checked = datetime.fromisoformat(place.tourism_metadata.get("summary_checked_at") or "")
    except ValueError:
        return True
    return due(checked, now)


def needs_enrichment(place, now):
    if place.tourism_metadata.get("ended"):
        return False
    return (summary_due(place, now) or (place.wikidata_id and (due(place.wikidata_checked_at, now) or needs_status_check(place)))
            or (not has_photo(place) and place.tourism_metadata.get("files") and due(place.photo_checked_at, now))
            or (english_article(place.wikipedia) and needs_views(place.pageviews_checked_at, now)
                and (place.popularity_views is None or needs_views(place.popularity_updated_at, now))))


def enrich_wikidata(http, places, report):
    # Спочатку необроблені QID. Порожня успішна відповідь також має дату перевірки.
    pending = [p for p in places if p.wikidata_id and not p.tourism_metadata.get("ended")
               and (due(p.wikidata_checked_at, report.now) or needs_status_check(p))]
    # Черга не залежить від поточної оцінки: потенційно значущі QID із неповними даними йдуть першими.
    pending.sort(key=lambda p: (not needs_status_check(p), p.wikidata_checked_at is not None,
                                -enrichment_potential(p, report.interests)))
    identifiers = list(dict.fromkeys(p.wikidata_id for p in pending))[:MAX_ENTITIES]
    checked = set()

    def lookup(client, ids):
        data = fetch_entities(client, ids, include_languages=True)
        checked.update(ids)
        return data

    knowledge = batch_lookup(http, identifiers, lookup, "Wikidata", report.errors)
    report.counts["wikidata_enriched"] = len(knowledge)
    for place in places:
        if place.wikidata_id not in checked:
            continue
        place.wikidata_checked_at = report.now
        data = knowledge.get(place.wikidata_id)
        if not data:
            continue
        place.tourism_metadata["status_checked"] = True
        for key in ("ended", "official_residence", "government_use"):
            if data.get(key):
                place.tourism_metadata[key] = True
        for key in ("part_of", "has_parts"):
            if data.get(key):
                place.tourism_metadata[key] = data[key]
        if not place.name_uk:
            if data["name_uk"]:
                place.name = data["name_uk"]
                place.name_uk = True
            elif place.discovery_source != "geoapify" and data["name"]:
                place.name = data["name"]
        for key in ("description", "website_url", "wikipedia"):
            if data[key]:
                if key == "description" and place.description_language == "uk" and data["description_language"] != "uk":
                    continue
                if key == "wikipedia" and english_article(place.wikipedia) and not english_article(data[key]):
                    continue
                setattr(place, key, data[key])
        if data["description"] and place.description_language != "uk":
            place.description_language = data["description_language"]
        if data["languages"]:
            place.tourism_metadata["languages"] = data["languages"]
        if data["files"]:
            place.tourism_metadata["files"] = list(data["files"])


WIKIPEDIA_LIMIT = 60
# Запити до Вікіпедії не мають забрати резерв, потрібний для Pageviews і Commons.
WIKIPEDIA_RESERVE = 12


def add_lead_image(place, name):
    """Головне зображення статті стає першим варіантом для Commons, якщо фото ще немає й файл не пробували."""
    files = list(place.tourism_metadata.get("files") or [])
    if name and not has_photo(place) and name not in files:
        place.tourism_metadata["files"] = [name, *files]
        # Нова перевірка Commons у цьому ж запуску: попередні файли могли не пройти ліцензійну перевірку.
        place.photo_checked_at = None


def enrich_wikipedia(http, places, report, limit=WIKIPEDIA_LIMIT):
    """Український опис і головне зображення зі статті Вікіпедії. Збій джерела не скасовує інші дані."""
    pending = [place for place in places if summary_due(place, report.now)][:limit]
    if not pending:
        return
    groups = defaultdict(list)
    for place in pending:
        groups[english_article(place.wikipedia).replace("_", " ")].append(place)
    english, ukrainian, failed = {}, {}, False
    try:
        titles = list(groups)
        for index in range(0, len(titles), WIKIPEDIA_BATCH):
            if http.remaining_requests <= WIKIPEDIA_RESERVE:
                raise SourceError("Вичерпано бюджет HTTP.")
            english.update(fetch_pages(http, "en", titles[index:index + WIKIPEDIA_BATCH], links=True))
        translated = list(dict.fromkeys(page["uk_title"] for page in english.values() if page["uk_title"]))
        for index in range(0, len(translated), WIKIPEDIA_BATCH):
            if http.remaining_requests <= WIKIPEDIA_RESERVE:
                raise SourceError("Вичерпано бюджет HTTP.")
            ukrainian.update(fetch_pages(http, "uk", translated[index:index + WIKIPEDIA_BATCH]))
    except SourceError as error:
        report.errors["Wikipedia"] = str(error)
        failed = True
    for title, group in groups.items():
        page = english.get(title)
        for place in group:
            if page:
                add_lead_image(place, page["image"])
                local = ukrainian.get(page["uk_title"]) if page["uk_title"] else None
                text = tidy_summary(local["extract"]) if local else None
                if text:
                    place.tourism_metadata["summary"] = {"text": text, "url": article_url("uk", local["title"])}
                    report.counts["wikipedia_summaries"] += 1
                if local:
                    add_lead_image(place, local["image"])
            if not failed:
                place.tourism_metadata["summary_checked_at"] = report.now.isoformat()


def enrich_images(http, ranked_places, options, limit, report):
    candidates = [place for place in ranked_places if place.external_id in options and not has_photo(place)][:limit]
    photos = {}
    for index in range(MAX_IMAGE_OPTIONS):
        plans = [(place, options[place.external_id][index]) for place in candidates
                 if not has_photo(place) and index < len(options[place.external_id])]
        if not plans:
            break
        pending = list(dict.fromkeys(name for _, name in plans if name not in report.images.requested))
        if pending:
            if not http.remaining_requests:
                report.errors["Wikimedia Commons"] = "Вичерпано бюджет HTTP."
                break
            try:
                photos.update(fetch_images(http, pending, report.images))
            except SourceError as error:
                report.errors["Wikimedia Commons"] = str(error)
                report.images.rejected.update(dict.fromkeys(pending, "помилка запиту Commons"))
                break
        for place, name in plans:
            for key, value in photos.get(name, {}).items():
                setattr(place, key, value)
    for place in candidates:
        if has_photo(place) or "Wikimedia Commons" not in report.errors:
            place.photo_checked_at = report.now


def update_views(http, places, now, report, limit, reserve):
    eligible = defaultdict(list)
    for place in places:
        article = english_article(place.wikipedia)
        if place.tourism_metadata.get("ended"):
            report.pageviews_status[place.external_id] = "об’єкт припинив роботу"
        elif place.popularity_views is not None and not needs_views(place.popularity_updated_at, now):
            report.pageviews_status[place.external_id] = "повний період із кешу"
        elif not needs_views(place.pageviews_checked_at, now):
            report.pageviews_status[place.external_id] = "статистики за період немає, уже перевірено"
        elif not article:
            report.pageviews_status[place.external_id] = "немає англомовної статті"
        else:
            eligible[article].append(place)

    # Спочатку статті без виміру, серед них — із найвищим потенціалом (а не найвищою оцінкою).
    queue = sorted(eligible.items(), key=lambda pair: (
        all(p.popularity_views is not None for p in pair[1]),
        -max(enrichment_potential(p, report.interests) for p in pair[1])))
    for index, (article, candidates) in enumerate(queue):
        ids = [place.external_id for place in candidates]
        if index >= limit:
            report.pageviews_status.update(dict.fromkeys(ids, "поза лімітом кандидатів"))
            continue
        if http.remaining_requests <= reserve or "Pageviews" in report.errors:
            reason = "джерело Pageviews недоступне" if "Pageviews" in report.errors else "поза бюджетом HTTP"
            report.pageviews_status.update(dict.fromkeys(ids, reason))
            continue
        try:
            views = fetch_views(http, article, now.date(), retry=http.remaining_requests > reserve + 1)
        except SourceError as error:
            report.errors["Pageviews"] = str(error)
            report.pageviews_status.update(dict.fromkeys(ids, "помилка запиту Pageviews"))
            continue
        for place in candidates:
            place.pageviews_checked_at = now
        if views is None:
            report.counts["unavailable_views"] += 1
            report.pageviews_status.update(dict.fromkeys(ids, "немає повної статистики за три місяці"))
            continue
        for place in candidates:
            place.popularity_views = views
            place.popularity_updated_at = now
            report.pageviews_status[place.external_id] = "повний період отримано"

    report.counts["complete_views"] = sum(place.popularity_views is not None
                                          and not needs_views(place.popularity_updated_at, now)
                                          for place in places)


def wikidata_places(http, city, localities, radius, nearby_radius, cache, refresh, now, report):
    result = discover_wikidata(http, city["latitude"], city["longitude"], radius=radius,
                               nearby_radius=nearby_radius, cache=cache, now=now, refresh=refresh)
    places = discovered_places(result, now)
    report.wikidata = result
    report.errors.update(result.errors)
    report.counts["wikidata_candidates"] = len(result.candidates)
    report.rejected.extend(("Wikidata", *item) for item in result.rejected)
    rejected = []
    verified = assign_wikidata_locations(places, city, localities, radius, nearby_radius, report.counts, rejected)
    report.rejected.extend(rejected)
    return verified


def collect_places(http, latitude, longitude, cached=(), *, refresh=False, now=None,
                   source="geoapify", country=None, radius=DEFAULT_RADIUS, api_key=None,
                   endpoints=DEFAULT_ENDPOINTS, candidate_limit=DEFAULT_CANDIDATES, interests=(),
                   city=None, localities=(), nearby_radius=0, enrich_only=False, progressive=False,
                   wikidata=None, wikidata_refresh=False, summaries=False):
    if source not in ("geoapify", "overpass"):
        raise ValueError("Невідоме джерело туристичних місць.")
    if type(candidate_limit) is not int or not 1 <= candidate_limit <= MAX_CANDIDATES:
        raise ValueError(f"Ліміт кандидатів має бути від 1 до {MAX_CANDIDATES}.")
    source_label = "Geoapify" if source == "geoapify" else "Overpass"
    now = now or datetime.now(timezone.utc)
    report = ImportReport(interests=frozenset(interests), now=now)
    discovery = not enrich_only and (refresh or not discovery_is_fresh(cached, now))
    discovered = []
    if discovery:
        try:
            if source == "geoapify":
                places, counts = fetch_geoapify(http, latitude, longitude, country, radius, api_key,
                                                 nearby_radius=nearby_radius)
                if city:
                    places = assign_locations(places, city, localities, radius, nearby_radius, counts)
            else:
                places, counts = fetch_overpass(http, latitude, longitude, endpoints)
            report.counts.update(counts)
            if not places and counts["received"]:
                report.counts["fully_filtered"] = 1
            elif places:
                discovered = places
                report.searched = True
        except GeoapifyError as error:
            report.counts.update(error.counts)
            report.errors[source_label] = str(error)
        except SourceError as error:
            report.errors[source_label] = str(error)
    if wikidata is not None and city:
        # Wikidata Query Service — незалежне додаткове джерело. Його збій не скасовує Geoapify і кеш.
        discovered = discovered + wikidata_places(http, city, localities, radius, nearby_radius,
                                                  wikidata, wikidata_refresh, now, report)
    if discovered:
        report.places = merge_discovery(discovered, cached, now, report.counts)
        report.wikidata_matched = report.counts["wikidata_matched"]
        report.wikidata_new = report.counts["wikidata_new"]
    if progressive or (cached and (not discovery or source_label in report.errors or report.counts["fully_filtered"])):
        report.cached = bool(cached and not report.searched)
        seen = {p.external_id for p in report.places}
        report.places.extend(replace(p, categories=set(p.categories), tourism_metadata=dict(p.tourism_metadata))
                             for p in cached if p.external_id not in seen)

    def ranking(place):
        return route_rank(place, report.interests, now)

    report.places.sort(key=ranking)
    if progressive or discovery and not report.cached and source_label not in report.errors:
        enrich_wikidata(http, report.places, report)
        report.places.sort(key=ranking)
    if summaries:
        enrich_wikipedia(http, report.places, report)
    options = {p.external_id: p.tourism_metadata["files"] for p in report.places
               if not p.tourism_metadata.get("ended") and p.tourism_metadata.get("files") and due(p.photo_checked_at, now)}
    report.counts["has_p18"] = len(options)
    # До двох спроб на кожну хвилю Commons. Pageviews не витрачає цей резерв.
    reserve = 2 * max((len(options.get(place.external_id, ())) for place in report.places
                       if not has_photo(place)), default=0)
    update_views(http, report.places, now, report, candidate_limit, reserve)
    report.places.sort(key=ranking)
    enrich_images(http, report.places, options, candidate_limit, report)
    report.places.sort(key=ranking)
    existing = {p.external_id for p in cached}
    changed = report.changed()
    report.counts["new"] = sum(p.external_id not in existing for p in changed)
    report.counts["updated"] = len(changed) - report.counts["new"]
    report.requests = http.request_count
    report.requests_by_service = dict(http.request_counts)
    return report
