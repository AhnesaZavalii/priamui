from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import re
from urllib.parse import quote, urlsplit

from services.tourism_http import OVERPASS_RETRY_STATUSES, SourceError, clean_text, web_url


ENDPOINT = "https://overpass-api.de/api/interpreter"
FALLBACK_ENDPOINT = "https://overpass.private.coffee/api/interpreter"
DEFAULT_ENDPOINTS = (ENDPOINT, FALLBACK_ENDPOINT)
RADIUS = 4000
SEARCH_GROUPS = (
    ("пам’ятки й культура", (1, 2, 3, 9)),
    ("природа й дозвілля", (4, 6, 8, 10)),
    ("заклади й крамниці", (5, 7, 11)),
)
NOTABLE_CATEGORIES = (1, 2, 3, 9)
NAME_FILTER = '[~"^name(:uk|:en)?$"~"."]'
CATEGORY_TAGS = {
    1: {"tourism": {"attraction"}, "amenity": {"place_of_worship"}},
    2: {"historic": {"castle", "monument", "memorial", "ruins", "archaeological_site",
                     "fort", "city_gate", "building"}},
    3: {"tourism": {"museum", "gallery", "artwork"}, "amenity": {"theatre", "arts_centre"}},
    4: {"leisure": {"park", "garden", "nature_reserve"}, "natural": {"waterfall", "peak"}},
    5: {"amenity": {"restaurant", "cafe", "fast_food", "ice_cream"}},
    6: {"tourism": {"theme_park", "zoo", "aquarium"}, "leisure": {"water_park", "amusement_arcade"},
        "amenity": {"cinema"}},
    7: {"shop": {"mall", "department_store", "boutique", "gift", "clothes"},
        "amenity": {"marketplace"}},
    8: {"natural": {"beach"}, "leisure": {"beach_resort", "picnic_table"}, "tourism": {"picnic_site"}},
    9: {"tourism": {"viewpoint"}, "tower:type": {"observation"}},
    10: {"leisure": {"sports_centre", "climbing", "fitness_station"},
         "sport": {"climbing", "canoe", "skiing"}, "route": {"hiking", "bicycle"}},
    11: {"amenity": {"nightclub", "bar", "pub", "biergarten"}},
}


@dataclass
class Place:
    external_id: str
    osm_type: str | None
    name: str
    latitude: float
    longitude: float
    categories: set[int] = field(default_factory=set)
    address: str | None = None
    opening_hours: str | None = None
    fee: str | None = None
    website_url: str | None = None
    wikidata_id: str | None = None
    wikipedia: str | None = None
    description: str | None = None
    image_url: str | None = None
    image_license: str | None = None
    image_attribution: str | None = None
    popularity_views: int | None = None
    popularity_updated_at: datetime | None = None
    updated_at: datetime | None = None
    discovery_source: str = "overpass"
    name_uk: bool = False
    relevance: int = 0
    description_language: str | None = None
    storage_source: str | None = None
    city_id: int | None = None
    tourism_metadata: dict = field(default_factory=dict)
    wikidata_checked_at: datetime | None = None
    pageviews_checked_at: datetime | None = None
    photo_checked_at: datetime | None = None
    assessed_at: datetime | None = None
    distance_m: int | None = None


def valid_coordinates(latitude, longitude):
    return (type(latitude) in (int, float) and type(longitude) in (int, float)
            and -90 <= latitude <= 90 and -180 <= longitude <= 180)


def area_filter(latitude, longitude, radius):
    if not valid_coordinates(latitude, longitude):
        raise ValueError("Некоректні координати Overpass.")
    return f"(around:{radius},{latitude:.6f},{longitude:.6f})"


def category_block(area, rules, limit, extra_filter=""):
    selectors = [
        f'nwr{area}{NAME_FILTER}{extra_filter}["{key}"~"^({"|".join(sorted(values))})$"];'
        for key, values in rules.items()
    ]
    return f'({"".join(selectors)});out body center {limit};out count;'


def build_queries(latitude, longitude, limit=45):
    if not valid_coordinates(latitude, longitude) or type(limit) is not int or not 1 <= limit <= 60:
        raise ValueError("Некоректні координати або ліміт Overpass.")
    area = area_filter(latitude, longitude, RADIUS)
    # Культурні місця з енциклопедичним посиланням мають окрему квоту.
    notable = [
        category_block(area, CATEGORY_TAGS[number], limit, '[~"^(wikidata|wikipedia)$"~"."]')
        for number in NOTABLE_CATEGORIES
    ]
    yield ("пам’ятки з Wikidata або Wikipedia", "[out:json][timeout:18];" + "\n".join(notable),
           (limit,) * len(notable))
    for name, categories in SEARCH_GROUPS:
        blocks = [category_block(area, CATEGORY_TAGS[number], limit) for number in categories]
        yield name, "[out:json][timeout:18];" + "\n".join(blocks), (limit,) * len(blocks)


def endpoint_pair(primary, fallback):
    endpoints = []
    for value in (primary, fallback):
        url = web_url(value)
        if not url:
            raise ValueError("Адреса Overpass має бути URL із HTTPS.")
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or not parts.path.endswith("/interpreter")):
            raise ValueError("Вкажіть HTTPS-адресу Overpass /interpreter без параметрів або облікових даних.")
        endpoints.append(url)
    return tuple(dict.fromkeys(endpoints))


def checked_elements(result, limits):
    elements = result.get("elements")
    if not isinstance(elements, list) or "remark" in result:
        raise SourceError("Overpass повернув неповну або некоректну вибірку.")

    rows = []
    sections = capped = segment_size = 0
    # Після кожної обмеженої вибірки очікуємо підсумок її повного набору.
    for item in elements:
        if isinstance(item, dict) and item.get("type") == "count":
            tags = item.get("tags")
            total = tags.get("total") if isinstance(tags, dict) else None
            if isinstance(total, str) and re.fullmatch(r"[0-9]{1,18}", total):
                total = int(total)
            if (sections >= len(limits) or type(total) is not int or total < 0
                    or segment_size != min(total, limits[sections])):
                raise SourceError("Overpass повернув неповну вибірку: кількість елементів не збігається.")
            capped += total > limits[sections]
            sections += 1
            segment_size = 0
        else:
            rows.append(item)
            segment_size += 1
    if sections != len(limits) or segment_size:
        raise SourceError("Overpass повернув неповну вибірку: відсутній підсумок групи.")
    return rows, capped


def request_batches(http, batches, endpoints, *, timeout=(5, 30)):
    server = 0
    for index, (group, query, limits) in enumerate(batches):
        if index:
            http.pause(1)
        while True:
            try:
                result = http.json("POST", endpoints[server], data={"data": query},
                                   overpass_group=group, timeout=timeout)
                yield checked_elements(result, limits)
                break
            except SourceError as error:
                can_switch = ((error.status in OVERPASS_RETRY_STATUSES or error.network)
                              and error.retry_after <= 8 and server + 1 < len(endpoints))
                if not can_switch:
                    raise SourceError(f"{group}: {error}") from error
                http.pause(max(1, error.retry_after))
                server += 1


def probe_overpass(http, latitude, longitude, endpoints=DEFAULT_ENDPOINTS):
    area = area_filter(latitude, longitude, 25)
    batches = [("перевірка доступності", f"[out:json][timeout:5];node{area};out ids 1;out count;", (1,))]
    for elements, _ in request_batches(http, batches, endpoints, timeout=(5, 12)):
        return len(elements)


def qid(value):
    return value if isinstance(value, str) and re.fullmatch(r"Q[1-9][0-9]{0,28}", value) else None


def wikipedia_url(language, article):
    article = clean_text(article, 500)
    if article and re.fullmatch(r"[a-z][a-z0-9-]{0,14}", language):
        return f"https://{language}.wikipedia.org/wiki/{quote(article.replace(' ', '_'), safe='')}"
    return None


def tagged_wikipedia(value):
    value = clean_text(value)
    if not value:
        return None
    if value.startswith(("http://", "https://")):
        value = web_url(value)
        if value:
            url = urlsplit(value)
            if (re.fullmatch(r"[a-z][a-z0-9-]{0,14}\.wikipedia\.org", url.hostname)
                    and url.path.startswith("/wiki/") and len(url.path) > 6):
                return value
        return None
    language, separator, title = value.partition(":")
    return wikipedia_url(language, title) if separator else None


def osm_place(element):
    if not isinstance(element, dict):
        return None
    tags = element.get("tags")
    kind = element.get("type")
    identifier = element.get("id")
    if (not isinstance(tags, dict) or kind not in ("node", "way", "relation")
            or type(identifier) is not int or not 0 < identifier < 2**63):
        return None
    if (tags.get("access") in ("private", "no") or tags.get("disused") == "yes"
            or tags.get("abandoned") == "yes" or tags.get("demolished") == "yes"):
        return None
    name = next((value for key in ("name:uk", "name", "name:en")
                 if (value := clean_text(tags.get(key), 255))), None)
    point = element if kind == "node" else element.get("center")
    if not isinstance(point, dict) or not name:
        return None
    latitude, longitude = point.get("lat"), point.get("lon")
    if not valid_coordinates(latitude, longitude):
        return None
    categories = {number for number, rules in CATEGORY_TAGS.items()
                  if any(isinstance(tags.get(key), str) and tags[key] in values
                         for key, values in rules.items())}
    if not categories:
        return None
    street_address = " ".join(filter(None, (clean_text(tags.get("addr:street")),
                                            clean_text(tags.get("addr:housenumber")))))
    address = clean_text(tags.get("addr:full")) or ", ".join(filter(None, (
        street_address, clean_text(tags.get("addr:city")), clean_text(tags.get("addr:postcode")),
    ))) or None
    return Place(
        f"{kind}:{identifier}", kind, name, latitude, longitude, categories,
        address=address, opening_hours=clean_text(tags.get("opening_hours")),
        fee=clean_text(tags.get("fee")),
        website_url=web_url(tags.get("contact:website")) or web_url(tags.get("website")),
        wikidata_id=qid(tags.get("wikidata")), wikipedia=tagged_wikipedia(tags.get("wikipedia")),
        name_uk=bool(clean_text(tags.get("name:uk"), 255)),
        tourism_metadata={
            "tags": {k: tags[k] for k in ("tourism", "building", "historic", "leisure", "amenity", "castle_type",
                                          "place", "highway", "tunnel", "dog", "office", "government",
                                          "destroyed", "razed", "permanently_closed") if isinstance(tags.get(k), str)},
            "heritage": tags.get("heritage") not in (None, "", "no", "0"),
        },
    )


def fetch_places(http, latitude, longitude, endpoints=DEFAULT_ENDPOINTS):
    places = {}
    counts = Counter(received=0)
    batches = build_queries(latitude, longitude)
    for elements, capped in request_batches(http, batches, endpoints):
        counts["received"] += len(elements)
        counts["capped"] += capped
        for element in elements:
            place = osm_place(element)
            if place is None:
                counts["skipped"] += 1
            elif place.external_id in places:
                places[place.external_id].categories.update(place.categories)
                counts["duplicates"] += 1
            else:
                places[place.external_id] = place
    return list(places.values()), counts
