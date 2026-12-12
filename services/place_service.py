from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from math import asin, cos, log10, radians, sin, sqrt

from services.geoapify_service import DEFAULT_RADIUS, GeoapifyError, fetch_places as fetch_geoapify
from services.overpass_service import DEFAULT_ENDPOINTS, fetch_places as fetch_overpass
from services.pageviews_service import english_article, fetch_views, needs_views
from services.tourism_http import SourceError
from services.wikidata_service import BATCH_SIZE, MAX_IMAGE_OPTIONS, ImageDiagnostics, fetch_entities, fetch_images


DISCOVERY_TTL = timedelta(days=7)
MAX_ENTITIES = 80
DEFAULT_CANDIDATES = 30
MAX_CANDIDATES = 40
MERGE_DISTANCE_METERS = 150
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


def distance_metres(first, second):
    lat1, lat2 = radians(first.latitude), radians(second.latitude)
    delta_lon = radians(first.longitude - second.longitude)
    a = sin((lat1 - lat2) / 2)**2 + cos(lat1) * cos(lat2) * sin(delta_lon / 2)**2
    return 12_742_000 * asin(sqrt(min(1, a)))


def matching_place(place, exact, by_qid):
    if place.external_id in exact:
        return exact[place.external_id]
    if place.wikidata_id:
        close = [candidate for candidate in by_qid.get(place.wikidata_id, ())
                 if distance_metres(place, candidate) <= MERGE_DISTANCE_METERS]
        if len(close) == 1:
            return close[0]
    return None


def place_indexes(places):
    by_qid = defaultdict(list)
    exact = {}
    for place in places:
        exact[place.external_id] = place
        if place.wikidata_id:
            by_qid[place.wikidata_id].append(place)
    return exact, by_qid


def discovery_is_fresh(cached, now):
    return any(place.updated_at and place.updated_at >= now - DISCOVERY_TTL for place in cached)


def significance(place):
    landmarks = len(place.categories & {1, 2, 3, 4, 6, 8, 9})
    return (-place.relevance, -int(bool(english_article(place.wikipedia))), -int(bool(place.wikidata_id)),
            -landmarks, -len(place.categories), place.external_id)


def has_photo(place):
    return bool(place.image_url and place.image_license and place.image_attribution)


def route_rank(place, interests=()):
    matches = len(place.categories.intersection(interests))
    landmark = bool(place.categories & {1, 2, 3, 4, 6, 8, 9, 10})
    evidence = int(bool(place.wikidata_id)) + int(bool(place.description)) + int(has_photo(place))
    score = 2 * place.relevance + 5 * min(2, matches) + 4 * landmark + evidence
    if place.popularity_views is not None:
        score += min(10, int(2 * log10(1 + place.popularity_views)))
    return (-score, *significance(place))


def merge_discovery(discovered, cached, now, counts):
    old_exact, old_qids = place_indexes(cached)
    exact, by_qid = place_indexes([])
    for place in sorted(discovered, key=lambda item: (item.osm_type is None, significance(item))):
        previous = matching_place(place, old_exact, old_qids)
        if previous is not None:
            if place.external_id != previous.external_id:
                counts["duplicates"] += 1
                place.external_id, place.osm_type = previous.external_id, previous.osm_type
                place.latitude, place.longitude = previous.latitude, previous.longitude
            place.categories.update(previous.categories)
            if not place.name_uk and (previous.wikidata_id or place.discovery_source == "geoapify"):
                place.name = previous.name
            for key in OPTIONAL_FIELDS:
                if getattr(place, key) is None:
                    setattr(place, key, getattr(previous, key))
        duplicate = matching_place(place, exact, by_qid)
        if duplicate is not None:
            counts["duplicates"] += 1
            duplicate.categories.update(place.categories)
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


def enrich_wikidata(http, places, report):
    identifiers = list(dict.fromkeys(place.wikidata_id for place in places if place.wikidata_id))
    knowledge = batch_lookup(http, identifiers[:MAX_ENTITIES], fetch_entities, "Wikidata", report.errors)
    report.counts["wikidata_enriched"] = len(knowledge)
    options = {}
    for place in places:
        data = knowledge.get(place.wikidata_id)
        if not data:
            continue
        if not place.name_uk:
            if data["name_uk"]:
                place.name = data["name_uk"]
                place.name_uk = True
            elif place.discovery_source != "geoapify" and data["name"]:
                place.name = data["name"]
        for key in ("description", "website_url", "wikipedia"):
            if data[key]:
                setattr(place, key, data[key])
        if data["description"]:
            place.description_language = data["description_language"]
        if data["files"]:
            options[place.external_id] = data["files"]
    report.counts["has_p18"] = len(options)
    return options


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


def update_views(http, places, now, report, limit, reserve):
    eligible = defaultdict(list)
    for place in places:
        article = english_article(place.wikipedia)
        if place.popularity_views is not None and not needs_views(place.popularity_updated_at, now):
            report.pageviews_status[place.external_id] = "повний період із кешу"
        elif not article:
            report.pageviews_status[place.external_id] = "немає англомовної статті"
        else:
            eligible[article].append(place)

    for index, (article, candidates) in enumerate(eligible.items()):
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


def collect_places(http, latitude, longitude, cached=(), *, refresh=False, now=None,
                   source="geoapify", country=None, radius=DEFAULT_RADIUS, api_key=None,
                   endpoints=DEFAULT_ENDPOINTS, candidate_limit=DEFAULT_CANDIDATES, interests=()):
    if source not in ("geoapify", "overpass"):
        raise ValueError("Невідоме джерело туристичних місць.")
    if type(candidate_limit) is not int or not 1 <= candidate_limit <= MAX_CANDIDATES:
        raise ValueError(f"Ліміт кандидатів має бути від 1 до {MAX_CANDIDATES}.")
    source_label = "Geoapify" if source == "geoapify" else "Overpass"
    now = now or datetime.now(timezone.utc)
    report = ImportReport(interests=frozenset(interests))
    discovery = refresh or not discovery_is_fresh(cached, now)
    if discovery:
        try:
            if source == "geoapify":
                places, counts = fetch_geoapify(http, latitude, longitude, country, radius, api_key)
            else:
                places, counts = fetch_overpass(http, latitude, longitude, endpoints)
            report.counts.update(counts)
            if not places and counts["received"]:
                report.counts["fully_filtered"] = 1
            elif places:
                report.places = merge_discovery(places, cached, now, report.counts)
        except GeoapifyError as error:
            report.counts.update(error.counts)
            report.errors[source_label] = str(error)
        except SourceError as error:
            report.errors[source_label] = str(error)
    if cached and (not discovery or source_label in report.errors or report.counts["fully_filtered"]):
        report.cached = True
        report.places = [replace(place, categories=set(place.categories)) for place in cached]

    def ranking(place):
        return route_rank(place, report.interests)

    report.places.sort(key=ranking)
    options = {}
    if discovery and not report.cached and source_label not in report.errors:
        options = enrich_wikidata(http, report.places, report)
        report.places.sort(key=ranking)
    # До двох спроб на кожну хвилю Commons. Pageviews не витрачає цей резерв.
    reserve = 2 * max((len(options.get(place.external_id, ())) for place in report.places
                       if not has_photo(place)), default=0)
    update_views(http, report.places, now, report, candidate_limit, reserve)
    report.places.sort(key=ranking)
    enrich_images(http, report.places, options, candidate_limit, report)
    report.places.sort(key=ranking)
    report.requests = http.request_count
    report.requests_by_service = dict(http.request_counts)
    return report
