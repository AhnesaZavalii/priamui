from collections import Counter
from hashlib import sha256
import re

from services.overpass_service import Place, qid, tagged_wikipedia, valid_coordinates, wikipedia_url
from services.tourism_http import SourceError, clean_text, web_url


ENDPOINT = "https://api.geoapify.com/v2/places"
DEFAULT_RADIUS = 6000
NEARBY_RADIUS = 50000
SEARCH_VERSION = 2
CATEGORY_KEYS = {
    1: ("tourism.sights", "tourism.attraction", "heritage"),
    2: ("tourism.sights.archaeological_site", "tourism.sights.castle", "tourism.sights.building",
        "tourism.sights.fort", "tourism.sights.manor", "tourism.sights.memorial", "tourism.sights.place_of_worship",
        "tourism.sights.ruines", "heritage"),
    3: ("entertainment.museum", "entertainment.culture", "tourism.attraction.artwork"),
    4: ("leisure.park", "natural.protected_area", "natural.mountain.peak"),
    5: ("catering.restaurant", "catering.cafe", "catering.fast_food", "catering.ice_cream"),
    6: ("entertainment.zoo", "entertainment.aquarium", "entertainment.theme_park",
        "entertainment.water_park", "entertainment.cinema", "entertainment.bowling_alley"),
    7: ("commercial.shopping_mall", "commercial.marketplace", "commercial.gift_and_souvenir"),
    8: ("beach", "leisure.picnic.picnic_site", "leisure.spa"),
    9: ("tourism.attraction.viewpoint",),
    10: ("entertainment.activity_park", "entertainment.flying_fox", "entertainment.miniature_golf"),
    11: ("adult.nightclub", "catering.bar", "catering.pub", "catering.biergarten"),
}
# Окремі квоти для спадщини, культури, природи й закладів.
SEARCH_GROUPS = (
    (("tourism.sights", "tourism.attraction"), 100),
    (("heritage", "tourism.attraction.viewpoint"), 40),
    (("entertainment.museum", "entertainment.culture"), 60),
    (CATEGORY_KEYS[4], 40),
    (CATEGORY_KEYS[5], 40),
    (CATEGORY_KEYS[6], 40),
    (CATEGORY_KEYS[7], 40),
    (CATEGORY_KEYS[8] + CATEGORY_KEYS[10], 40),
    (CATEGORY_KEYS[11], 40),
    (("entertainment.museum",), 40),
    (("tourism.sights.place_of_worship.cathedral", "tourism.sights.tower", "tourism.sights.city_gate"), 40),
)
NEARBY_GROUPS = (
    (("entertainment.theme_park", "entertainment.water_park"), 20),
    (("entertainment.zoo", "entertainment.aquarium"), 20),
    (("tourism.sights.castle", "tourism.sights.manor", "tourism.sights.fort",
      "tourism.sights.archaeological_site"), 40),
)
OSM_TYPES = {"n": "node", "node": "node", "w": "way", "way": "way", "r": "relation", "relation": "relation"}


def object_dict(value):
    return value if isinstance(value, dict) else {}


def has_category(categories, key):
    return any(value == key or value.startswith(key + ".") for value in categories)


def osm_identity(raw):
    kind = clean_text(raw.get("osm_type"), 10)
    osm_type = OSM_TYPES.get(kind.lower()) if kind else None
    number = raw.get("osm_id")
    if type(number) is int:
        number = str(number)
    if osm_type and isinstance(number, str) and re.fullmatch(r"[1-9][0-9]{0,18}", number):
        if int(number) < 2**63:
            return f"{osm_type}:{number}", osm_type
    return None, None


def country_code(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z]{2}", value):
        return value.lower()
    return None


def wiki_link(value):
    if isinstance(value, dict):
        return (tagged_wikipedia(value.get("url")) or wikipedia_url("en", value.get("en"))
                or wikipedia_url("uk", value.get("uk")))
    return tagged_wikipedia(value)


def importance_score(value):
    if type(value) in (int, float) and 0 < value <= 100:
        return 2
    if isinstance(value, str):
        if re.fullmatch(r"[1-9][0-9]?", value):
            return 2
        return {"international": 4, "national": 3, "regional": 2, "local": 1}.get(value.lower(), 0)
    return 0


def parse_feature(feature, expected_country):
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        return None
    props = object_dict(feature.get("properties"))
    raw = object_dict(object_dict(props.get("datasource")).get("raw"))
    if (props.get("country_code") is not None and country_code(props["country_code"]) != expected_country
            or raw.get("access") in ("private", "no")
            or any(raw.get(key) == "yes" for key in ("disused", "abandoned", "demolished"))):
        return None

    categories = props.get("categories")
    if not isinstance(categories, list):
        return None
    categories = [value for value in categories if isinstance(value, str)]
    matched = {number for number, keys in CATEGORY_KEYS.items()
               if any(has_category(categories, key) for key in keys)}
    if not matched:
        return None

    names = object_dict(props.get("name_international"))
    uk_name = clean_text(names.get("uk"), 255) or clean_text(raw.get("name:uk"), 255)
    name = (uk_name or clean_text(raw.get("name"), 255) or clean_text(props.get("name"), 255)
            or clean_text(names.get("en"), 255))
    if not name:
        return None
    lat, lon = props.get("lat"), props.get("lon")
    if not valid_coordinates(lat, lon):
        geometry = object_dict(feature.get("geometry"))
        point = geometry.get("coordinates")
        if geometry.get("type") != "Point" or not isinstance(point, list) or len(point) != 2:
            return None
        lon, lat = point
        if not valid_coordinates(lat, lon):
            return None

    wiki = object_dict(props.get("wiki_and_media"))
    wikidata = (qid(wiki.get("wikidata")) or qid(object_dict(wiki.get("wikidata")).get("id"))
                or qid(raw.get("wikidata")))
    wikipedia = wiki_link(wiki.get("wikipedia")) or tagged_wikipedia(raw.get("wikipedia"))
    heritage = (has_category(categories, "heritage")
                or props.get("heritage") not in (None, "", False, "no", "0", {}, [])
                or raw.get("heritage") not in (None, "", False, "no", "0"))
    importance = importance_score(object_dict(props.get("historic")).get("importance"))
    explicit_exhibit = (
        raw.get("tourism") in ("exhibit", "museum_exhibit")
        or raw.get("museum") in ("exhibit", "exhibition")
        or raw.get("historic") in ("artifact", "sarcophagus")
        or raw.get("room") in ("exhibit", "exhibition")
        or raw.get("exhibit") not in (None, "", False, "no")
        or bool(re.search(r"\b(?:sarcophag(?:us|i|es?)|саркофаг\w*)\b", name, re.IGNORECASE))
    )
    if explicit_exhibit:
        return None
    if (not heritage and not wikipedia and importance < 2
            and (raw.get("building:part") not in (None, "", False, "no")
                 or raw.get("indoor") in ("room", "area")
                 or raw.get("part") == "yes")):
        return None
    if has_category(categories, "tourism.attraction.artwork") and not (
        heritage or wikipedia or wikidata or importance >= 2
    ):
        return None

    identity, osm_type = osm_identity(raw)
    if not identity:
        identifier = props.get("place_id")
        if (not isinstance(identifier, str) or not identifier or len(identifier) > 2048
                or not identifier.isascii() or not identifier.isalnum()):
            return None
        # Повний place_id може бути довшим за VARCHAR(100); його не обрізаємо.
        identity = "geo:" + sha256(identifier.encode("ascii")).hexdigest()

    visits = raw.get("tourism:visitors")
    notable_visits = (isinstance(visits, str) and re.fullmatch(r"[1-9][0-9]{0,11}", visits)
                      and int(visits) >= 10_000)
    relevance = (4 * bool(heritage) + importance + 2 * bool(wikipedia) + bool(wikidata)
                 + bool(notable_visits))
    return Place(
        identity, osm_type, name, lat, lon, matched,
        address=clean_text(props.get("formatted")) or clean_text(props.get("address_line2")),
        opening_hours=clean_text(props.get("opening_hours")) or clean_text(raw.get("opening_hours")),
        fee=clean_text(raw.get("fee")),
        website_url=web_url(props.get("website")) or web_url(raw.get("contact:website")) or web_url(raw.get("website")),
        wikidata_id=wikidata, wikipedia=wikipedia, discovery_source="geoapify",
        name_uk=bool(uk_name), relevance=relevance,
        tourism_metadata={
            "categories": sorted(set(categories)),
            "tags": {key: raw[key] for key in ("tourism", "building", "historic", "leisure", "amenity",
                                             "castle_type", "place", "highway", "tunnel", "dog", "office",
                                             "government", "destroyed", "razed", "permanently_closed")
                     if isinstance(raw.get(key), str) and len(raw[key]) <= 80},
            "city": clean_text(props.get("city"), 150) or clean_text(raw.get("addr:city"), 150),
            "country": country_code(props.get("country_code")),
            "heritage": bool(heritage), "importance": importance, "notable_visits": bool(notable_visits),
        },
    )


def request_features(http, latitude, longitude, country, radius, api_key, categories, limit, *, nearby=False):
    maximum = NEARBY_RADIUS if nearby else 20_000
    if not valid_coordinates(latitude, longitude) or type(radius) is not int or not 100 <= radius <= maximum:
        raise ValueError(f"Радіус Geoapify має бути від 100 до {maximum} м, а координати — коректними.")
    country = country_code(country)
    if not country:
        raise ValueError("Для Geoapify потрібен дволітерний код країни.")
    if not isinstance(api_key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", api_key):
        raise SourceError("Задайте коректну змінну середовища GEOAPIFY_API_KEY.")

    result = http.json("GET", ENDPOINT, retry=False, params={
        "categories": ",".join(categories),
        "filter": f"circle:{longitude},{latitude},{radius}|countrycode:{country}",
        "limit": limit, "lang": "uk", "apiKey": api_key,
    })
    features = result.get("features")
    if result.get("type") != "FeatureCollection" or not isinstance(features, list) or len(features) > limit:
        raise SourceError("Geoapify не повернула коректну колекцію об’єктів.")
    return features


def probe_geoapify(http, latitude, longitude, country, radius, api_key):
    return len(request_features(http, latitude, longitude, country, radius, api_key, ("tourism.sights",), 1))


def fetch_places(http, latitude, longitude, country, radius, api_key, *, nearby_radius=0):
    counts = Counter(received=0, geoapify_credits=0)
    places = []
    groups = SEARCH_GROUPS + (NEARBY_GROUPS if nearby_radius else ())
    for index, (categories, limit) in enumerate(groups):
        nearby = index >= len(SEARCH_GROUPS)
        if index:
            http.pause(.25)
        try:
            features = request_features(http, latitude, longitude, country, nearby_radius if nearby else radius,
                                        api_key, categories, limit, nearby=nearby)
        except SourceError as error:
            # Попередні групи можуть бути оплачені, але неповну вибірку не зберігаємо.
            raise GeoapifyError(str(error), counts) from None
        counts["received"] += len(features)
        counts["capped"] += len(features) == limit
        counts["geoapify_credits"] += (len(features) + 19) // 20
        for feature in features:
            place = parse_feature(feature, country_code(country))
            if place is None:
                counts["skipped"] += 1
            else:
                if nearby:
                    place.tourism_metadata["regional_search"] = True
                places.append(place)
    return places, counts


class GeoapifyError(SourceError):
    def __init__(self, message, counts):
        super().__init__(message)
        self.counts = counts
