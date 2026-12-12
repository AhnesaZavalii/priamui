from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
import unittest
from unittest.mock import Mock

import requests

from services.geoapify_service import (
    CATEGORY_KEYS, DEFAULT_RADIUS, ENDPOINT, SEARCH_GROUPS, fetch_places, parse_feature,
)
from services.place_service import collect_places
from services.tourism_http import API_KEY_FILTER, TourismHTTP


NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)
API_KEY = "fixture_key"
CITY = {"country": "FR", "api_key": API_KEY, "now": NOW}


def feature(*categories, raw=None, **properties):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [2.35, 48.85]},
        "properties": {
            "name": "Original", "categories": list(categories), "country_code": "fr",
            "place_id": "abc123", "datasource": {"raw": raw or {}}, **properties,
        },
    }


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def search_responses(*features):
    return [collection(*features), *(collection() for _ in SEARCH_GROUPS[1:])]


class GeoapifyTests(unittest.TestCase):
    def test_uses_grouped_circle_country_language_and_credit_rounding(self):
        http = Mock()
        results = [feature("tourism.sights", place_id=f"place{number}") for number in range(21)]
        http.json.side_effect = search_responses(*results)
        places, counts = fetch_places(http, 48.85341, 2.3488, "FR", DEFAULT_RADIUS, API_KEY)
        self.assertEqual(len(places), 21)
        self.assertEqual(counts["geoapify_credits"], 2)
        self.assertEqual(http.json.call_count, len(SEARCH_GROUPS))
        for call in http.json.call_args_list:
            self.assertEqual(call.args, ("GET", ENDPOINT))
            self.assertFalse(call.kwargs["retry"])
            params = call.kwargs["params"]
            self.assertEqual(params["filter"], "circle:2.3488,48.85341,6000|countrycode:fr")
            self.assertEqual((params["lang"], params["apiKey"]), ("uk", API_KEY))
        first, _, cultures, _, food, *_ = http.json.call_args_list
        self.assertEqual(first.kwargs["params"]["limit"], 100)
        self.assertIn("entertainment.museum", cultures.kwargs["params"]["categories"])
        self.assertNotIn("catering", cultures.kwargs["params"]["categories"])
        self.assertIn("catering.restaurant", food.kwargs["params"]["categories"])

    def test_categories_include_hierarchy_and_multiple_interests(self):
        self.assertEqual(set(CATEGORY_KEYS), set(range(1, 12)))
        keys = ("tourism.attraction", "tourism.sights.castle", "entertainment.museum",
                "leisure.park.garden", "catering.restaurant.french", "entertainment.zoo",
                "commercial.shopping_mall", "beach", "tourism.attraction.viewpoint",
                "entertainment.activity_park.climbing", "adult.nightclub")
        for number, key in enumerate(keys, 1):
            with self.subTest(key=key):
                self.assertIn(number, parse_feature(feature(key), "fr").categories)
        result = parse_feature(feature("tourism.sights.castle", "entertainment.museum"), "fr")
        self.assertEqual(result.categories, {1, 2, 3})
        self.assertIsNone(parse_feature(feature("commercial.weapons"), "fr"))
        self.assertIsNone(parse_feature(feature("leisure.park", country_code="be"), "fr"))

    def test_filters_minor_art_and_exhibits_but_retains_notable_sculpture(self):
        artwork = "tourism.attraction.artwork.sculpture"
        self.assertIsNone(parse_feature(feature(artwork), "fr"))
        self.assertIsNone(parse_feature(feature(artwork, name="Sarcophage antique", raw={"wikidata": "Q1"}), "fr"))
        self.assertIsNone(parse_feature(feature("tourism.sights.building", raw={"building:part": "yes"}), "fr"))
        self.assertIsNone(parse_feature(feature("tourism.sights", raw={"historic": "artifact"}), "fr"))
        self.assertIsNone(parse_feature(feature("leisure.park", name=None), "fr"))
        record = parse_feature(feature(artwork, heritage={"level": 2}, raw={"wikidata": "Q2"}), "fr")
        self.assertIsNotNone(record)
        self.assertGreater(record.relevance, 0)
        self.assertIsNotNone(parse_feature(feature("catering.cafe"), "fr"))

    def test_preserves_raw_metadata_and_stable_id(self):
        properties = feature("tourism.sights", name_international={"en": "English"},
                             formatted="Real address", opening_hours="Mo–Fr",
                             raw={"osm_type": "W", "osm_id": "42", "name:uk": "Вежа", "fee": "5–10 EUR",
                                  "wikipedia": "en:Example", "wikidata": "Q42"})
        result = parse_feature(properties, "fr")
        self.assertEqual((result.external_id, result.osm_type), ("way:42", "way"))
        self.assertEqual((result.name, result.name_uk, result.fee), ("Вежа", True, "5–10 EUR"))
        self.assertEqual((result.latitude, result.longitude), (48.85, 2.35))
        self.assertEqual((result.address, result.opening_hours), ("Real address", "Mo–Fr"))
        self.assertEqual(result.wikipedia, "https://en.wikipedia.org/wiki/Example")
        self.assertEqual(result.wikidata_id, "Q42")
        identifier = "abc" * 90
        opaque = parse_feature(feature("beach", place_id=identifier), "fr")
        self.assertEqual(opaque.external_id, "geo:" + sha256(identifier.encode()).hexdigest())
        self.assertIsNone(opaque.osm_type)
        self.assertNotEqual(opaque.external_id,
                            parse_feature(feature("beach", place_id=identifier + "z"), "fr").external_id)

    def test_localization_precedence_and_duplicate_categories(self):
        local = feature("tourism.sights", name_international={"uk": "Українська назва"},
                        raw={"osm_type": "n", "osm_id": 1, "wikidata": "Q1"})
        same = feature("entertainment.museum", raw={"osm_type": "node", "osm_id": 1, "wikidata": "Q1"})
        wiki_only = feature("tourism.sights", place_id="two", raw={"wikidata": "Q2"})
        original = feature("leisure.park", place_id="three", name="Nom original",
                           name_international={"en": "English name"}, raw={"wikidata": "Q3"})

        http = Mock(request_count=10, remaining_requests=48, request_counts={})
        http.json.side_effect = [*search_responses(local, same, wiki_only, original), {"entities": {
            "Q1": {"labels": {"uk": {"value": "Інша назва"}}},
            "Q2": {"labels": {"uk": {"value": "Назва Wikidata"}}},
            "Q3": {"labels": {"en": {"value": "English name"}}},
        }}]
        result = collect_places(http, 48, 2, **CITY)
        names = {place.name: place for place in result.places}
        self.assertEqual(set(names), {"Українська назва", "Назва Wikidata", "Nom original"})
        self.assertEqual(result.counts["duplicates"], 1)
        self.assertEqual(names["Українська назва"].categories, {1, 3})
        self.assertTrue(names["Назва Wikidata"].name_uk)

    def test_cache_avoids_http_and_partial_failure_does_not_replace_cache(self):
        item = parse_feature(feature("beach", place_id="cached"), "fr")
        item.updated_at = NOW
        mock_http = Mock(request_count=0, remaining_requests=48, request_counts={})
        report = collect_places(mock_http, 48, 2, [item], **CITY)
        self.assertTrue(report.cached)
        mock_http.json.assert_not_called()

        item.updated_at = NOW - timedelta(days=8)
        session = Mock()
        session.request.side_effect = [
            Mock(status_code=200, headers={}, json=Mock(return_value=collection(feature("beach")))),
            Mock(status_code=429, headers={"Retry-After": "4"}),
        ]
        http = TourismHTTP("fixture@example.com", session=session, pause=Mock())
        report = collect_places(http, 48, 2, [item], **CITY)
        self.assertTrue(report.cached)
        self.assertEqual(report.places[0].external_id, item.external_id)
        self.assertEqual(report.places[0].updated_at, item.updated_at)
        self.assertIn("HTTP 429", report.errors["Geoapify"])
        self.assertEqual(report.counts["geoapify_credits"], 1)
        self.assertEqual(http.request_count, 2)

    def test_malformed_response_and_errors_never_disclose_api_key(self):
        mock_http = Mock(request_count=1, remaining_requests=48, request_counts={})
        mock_http.json.return_value = {"features": []}
        report = collect_places(mock_http, 48, 2, **CITY)
        self.assertIn("коректну", report.errors["Geoapify"])
        session = Mock()
        session.request.side_effect = requests.ConnectionError("https://example.com/?apiKey=" + API_KEY)
        http = TourismHTTP("fixture@example.com", session=session, pause=Mock())
        report = collect_places(http, 48, 2, **CITY)
        self.assertNotIn(API_KEY, str(report.errors))
        self.assertEqual(http.request_count, 1)
        log = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, "", 0,
                                "%s", ("/v2/places?apiKey=" + API_KEY + "&lang=uk",), None)
        API_KEY_FILTER.filter(log)
        self.assertNotIn(API_KEY, log.getMessage())
        self.assertIn("lang=uk", log.getMessage())
