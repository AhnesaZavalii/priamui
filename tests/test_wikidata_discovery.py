"""Тести додаткового джерела Wikidata Query Service. Усі дані синтетичні, мережа не використовується."""

from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests

from scripts.import_places import print_report
from services.itinerary_schedule import make_candidates, schedule
from services.itinerary_service import generate
from services.overpass_service import Place
from services.place_quality import assess, enrichment_potential
from services.place_service import (
    ImportReport, assign_wikidata_locations, collect_places, distance_metres, merge_discovery, update_views,
)
from services.tourism_http import SourceError, TourismHTTP
from services.wikidata_service import parse_entity
from services import wikidata_discovery_service as wdqs
from services.wikidata_discovery_service import (
    CLASSES, GROUPS, Candidate, DiscoveryCache, DiscoveryResult, build_query, candidate_place,
    discover, discovered_places, parse_response,
)
from tests.test_itinerary import START, place as itinerary_place, snapshot


NOW = datetime(2027, 3, 1, 12, tzinfo=timezone.utc)
CITY = {"id": 1, "name": "Valmont", "latitude": 41.0, "longitude": 12.0, "country_code": "IT", "interests": []}
LOCALITIES = [
    {"id": 1, "name": "Valmont", "international_name": "Валмонт", "latitude": 41.0, "longitude": 12.0},
    {"id": 2, "name": "Sorel", "international_name": "Сорель", "latitude": 41.2, "longitude": 12.1},
    # Дві різні громади з однаковою назвою для перевірки неоднозначності.
    {"id": 3, "name": "Twin", "international_name": "Twin", "latitude": 41.02, "longitude": 12.02},
    {"id": 4, "name": "Twin", "international_name": "Twin", "latitude": 41.03, "longitude": 12.03},
    {"id": 5, "name": "Brook", "international_name": "Брук", "latitude": 41.03, "longitude": 12.0},
]


def cell(value):
    return {"type": "literal", "value": str(value)}


def row(identifier, latitude, longitude, links, hint, *, uk=None, en=None, admin=("Valmont",), country="IT",
        heritage=False, enwiki=None):
    result = {"item": cell(f"http://www.wikidata.org/entity/{identifier}"),
              "coord": cell(f"Point({longitude} {latitude})"), "sitelinks": cell(links), "hint": cell(hint),
              "heritage": cell(str(heritage).lower())}
    if country:
        result["country"] = cell(country)
    for key, value in (("uk", uk), ("en", en), ("enwiki", enwiki)):
        if value:
            result[key] = cell(value)
    for level, name in enumerate(admin, start=1):
        result[f"a{level}en"] = cell(name)
    return result


def answer(*rows):
    return {"head": {"vars": []}, "results": {"bindings": list(rows)}}


class FakeHTTP:
    """Підміна TourismHTTP: відповіді задаються за підказкою типу в тексті SPARQL-запиту."""

    def __init__(self, wdqs_rows=None, error=None, limit=72):
        self.rows = wdqs_rows or {}
        self.error = error
        self.limit = limit
        self.request_count = 0
        self.request_counts = Counter()
        self.queries = []
        self.pause = Mock()

    @property
    def remaining_requests(self):
        return self.limit - self.request_count

    def json(self, method, url, **kwargs):
        self.request_count += 1
        if url == wdqs.ENDPOINT:
            self.request_counts["WDQS"] += 1
            query = kwargs["params"]["query"]
            self.queries.append(query)
            if self.error:
                raise self.error
            center = re.search(r"Point\(([-0-9.]+) ([-0-9.]+)\)", query)
            radius = float(re.search(r'wikibase:radius "([0-9.]+)"', query)[1]) * 1000
            middle = SimpleNamespace(longitude=float(center[1]), latitude=float(center[2]))

            def inside(item):
                lon, lat = map(float, re.fullmatch(r"Point\(([-0-9.]+) ([-0-9.]+)\)", item["coord"]["value"]).groups())
                return distance_metres(middle, SimpleNamespace(latitude=lat, longitude=lon)) <= radius

            # Як справжній WDQS: повертаємо лише сутності з потрібним типом у межах радіуса запиту.
            rows = [item for hint, items in self.rows.items() if f'BIND("{hint}" AS ?hint)' in query
                    for item in items if inside(item)]
            return answer(*rows)
        self.request_counts["Інші"] += 1
        return None if kwargs.get("missing_ok") else {"entities": {}}


def candidate(identifier="Q1", *, links=50, hint="landmark", name="Old Tower", admin=("Valmont",),
              latitude=41.0, longitude=12.0, nearby=False, heritage=True):
    item = Candidate(identifier, latitude, longitude, links, {hint}, "landmarks", nearby, name_en=name,
                     countries={"it"}, heritage=heritage)
    for level, value in zip(item.admin, admin):
        level.add(value)
    return item


def wd_place(*args, **kwargs):
    return candidate_place(candidate(*args, **kwargs), NOW)


def geo_place(number, name, latitude, longitude, *, qid=None, tags=None, categories=None, **meta):
    return Place(f"node:{number}", "node", name, latitude, longitude, set(categories or {1}), wikidata_id=qid,
                 discovery_source="geoapify", city_id=1,
                 tourism_metadata={"tags": tags or {}, "heritage": False, "importance": 0, **meta})


def named(data, name, **changes):
    return {**data, "name": name, **changes}


def rated(name, qid=None, **metadata):
    row = {"name": name, "wikidata_id": qid, "wikipedia": "https://en.wikipedia.org/wiki/X" if qid else None,
           "tourism_metadata": metadata, "categories": {1}, "popularity_views": None}
    return assess(row, NOW)


class QueryTests(unittest.TestCase):
    def test_city_entertainment_limits_recursion_and_read_time(self):
        group = next(g for g in GROUPS if g.name == "entertainment")
        http = FakeHTTP()
        with patch.object(http, "json", wraps=http.json) as request:
            discover(http, 41.0, 12.0, radius=6000, nearby_radius=0, cache=None, now=NOW, groups=[group])
        self.assertEqual(request.call_count, 1)
        self.assertFalse(request.call_args.kwargs["retry"])
        self.assertEqual(request.call_args.kwargs["timeout"], (5, 20))
        self.assertNotIn("P279", http.queries[0])
        self.assertIn("wd:" + CLASSES["theme_park"], http.queries[0])

    def test_nearby_entertainment_uses_direct_types_only(self):
        group = next(g for g in GROUPS if g.name == "nearby_entertainment")
        query = build_query(group, 41.0, 12.0, 50000)
        self.assertNotIn("P279", query)
        self.assertIn("wdt:P31 ?class", query)
        for kind in ("amusement_park", "theme_park", "zoo", "aquarium"):
            self.assertIn("wd:" + CLASSES[kind], query)
        self.assertIn("wdt:P1566 ?a1geo", query)
        self.assertIn("LIMIT 25", query)

    def test_query_uses_around_service_limit_and_sitelinks_threshold(self):
        query = build_query(GROUPS[0], 41.0, 12.0, 6000)
        self.assertIn("SERVICE wikibase:around", query)
        self.assertIn('"Point(12.000000 41.000000)"^^geo:wktLiteral', query)
        self.assertIn('wikibase:radius "6.0"', query)
        self.assertIn(f"LIMIT {GROUPS[0].limit}", query)
        self.assertIn("FILTER(?sitelinks >= 25)", query)
        for identifier in wdqs.classes("tourist_attraction", "landmark"):
            self.assertIn(f"wd:{identifier}", query)
        self.assertNotIn("FILTER(?item", query)

    def test_heritage_branch_requires_designation_and_entertainment_has_no_threshold(self):
        heritage = next(group for group in GROUPS if group.name == "heritage")
        self.assertIn("?item wdt:P1435 ?designation", build_query(heritage, 41.0, 12.0, 6000))
        entertainment = next(group for group in GROUPS if group.name == "entertainment")
        self.assertIn("FILTER(?sitelinks >= 1)", build_query(entertainment, 41.0, 12.0, 6000))

    def test_invalid_coordinates_or_radius_are_rejected(self):
        for arguments in ((100, 12.0, 6000), (41.0, 12.0, 0), (41.0, 12.0, 60_000), (41.0, 12.0, "6000")):
            with self.assertRaises(ValueError):
                build_query(GROUPS[0], *arguments)

    def test_configuration_is_generic_and_has_only_declared_classes(self):
        source = Path(wdqs.__file__).read_text(encoding="utf-8")
        found = set(re.findall(r"\bQ[1-9][0-9]*\b", source))
        self.assertEqual(found, set(CLASSES.values()))
        for banned in ("Paris", "Париж", "Louvre", "Eiffel", "Versailles"):
            self.assertNotIn(banned, source)
        self.assertTrue(all(group.limit <= 40 for group in GROUPS))
        names = [group.name for group in GROUPS]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue({"entertainment", "nearby_entertainment"} <= set(names))


class ParseTests(unittest.TestCase):
    def test_rows_for_one_entity_are_merged_with_names_and_admin_levels(self):
        data = answer(
            row("Q10", 41.01, 12.01, 70, "landmark", uk="Стара вежа", en="Old Tower", admin=("District 3", "Valmont"),
                heritage=True, enwiki="https://en.wikipedia.org/wiki/Old_Tower"),
            row("Q10", 41.01, 12.01, 70, "building", en="Old Tower", admin=("Valmont",)),
        )
        found, rejected = parse_response(data, GROUPS[0])
        self.assertEqual(rejected, [])
        self.assertEqual(len(found), 1)
        item = found[0]
        self.assertEqual((item.qid, item.sitelinks, item.name_uk, item.countries), ("Q10", 70, "Стара вежа", {"it"}))
        self.assertEqual(item.admin[0], {"District 3", "Valmont"})
        self.assertTrue(item.heritage)
        self.assertEqual(item.wikipedia, "https://en.wikipedia.org/wiki/Old_Tower")
        self.assertEqual(item.hint(), "landmark")

    def test_incomplete_or_malformed_answer_is_an_error_not_an_empty_search(self):
        for data in ({}, {"results": {}}, {"results": {"bindings": "x"}}, None):
            with self.assertRaises(SourceError):
                parse_response(data, GROUPS[0])
        with self.assertRaises(SourceError):
            parse_response(answer("not a row"), GROUPS[0])

    def test_bad_rows_are_reported_with_reason(self):
        bad = row("Q11", 41.0, 12.0, "many", "landmark", en="X")
        far = row("Q12", 41.0, 12.0, 5, "landmark", en="Y")
        far["coord"] = cell("Point(999 41)")
        found, rejected = parse_response(answer(bad, far), GROUPS[0])
        self.assertEqual(found, [])
        self.assertEqual(len(rejected), 2)

    def test_place_requires_a_label_and_uses_stable_identifier(self):
        nameless = candidate("Q13", name=None)
        self.assertIsNone(candidate_place(nameless, NOW))
        result = DiscoveryResult(candidates=[nameless, candidate("Q14")])
        places = discovered_places(result, NOW)
        self.assertEqual([p.external_id for p in places], ["wd:Q14"])
        self.assertEqual(result.rejected, [("Q13", "немає української чи англійської назви")])
        self.assertEqual(places[0].wikidata_id, "Q14")
        self.assertEqual(places[0].discovery_source, "wikidata")
        self.assertIsNone(places[0].osm_type)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = DiscoveryCache(self.directory.name)

    def run_discovery(self, http, *, nearby=50_000, now=NOW, refresh=False):
        return discover(http, 41.0, 12.0, radius=6000, nearby_radius=nearby, cache=self.cache, now=now,
                        refresh=refresh)

    def test_one_query_per_group_and_nearby_groups_only_on_request(self):
        city_groups = [group for group in GROUPS if not group.nearby]
        http = FakeHTTP()
        self.run_discovery(http, nearby=0)
        self.assertEqual(http.request_counts["WDQS"], len(city_groups))
        http = FakeHTTP()
        self.run_discovery(http, nearby=50_000, now=NOW + timedelta(days=30))
        self.assertEqual(http.request_counts["WDQS"], len(GROUPS))
        first = [next(g for g in GROUPS if g.name == name) for name in ("nearby_entertainment", "nearby_sights")]
        self.assertEqual(http.queries[:2], [build_query(g, 41.0, 12.0, 50_000) for g in first])
        self.assertLessEqual(len(GROUPS), 12)

    def test_groups_keep_quotas_and_candidates_are_ordered_by_significance(self):
        http = FakeHTTP({"landmark": [row("Q1", 41.0, 12.0, 20, "landmark", en="Minor")],
                         "amusement": [row("Q2", 41.1, 12.1, 3, "amusement", en="Fun Park", admin=("Sorel",))],
                         "museum": [row("Q3", 41.0, 12.0, 90, "museum", en="Big Museum")]})
        result = self.run_discovery(http)
        self.assertEqual([item.qid for item in result.candidates], ["Q3", "Q1", "Q2"])
        # Парк на відстані 13 км не потрапляє в міську групу, але знаходиться виїзною.
        self.assertEqual((result.group_counts["entertainment"], result.group_counts["nearby_entertainment"]), (0, 1))
        self.assertTrue(result.complete)

    def test_cache_prevents_repeat_requests_and_refresh_ignores_it(self):
        first = FakeHTTP({"landmark": [row("Q1", 41.0, 12.0, 20, "landmark", en="Minor")]})
        self.run_discovery(first)
        second = FakeHTTP()
        result = self.run_discovery(second, now=NOW + timedelta(days=1))
        self.assertEqual(second.request_count, 0)
        self.assertEqual(len(result.cached_groups), len(GROUPS))
        self.assertEqual([item.qid for item in result.candidates], ["Q1"])
        self.assertTrue(self.cache.is_fresh(41.0, 12.0, 6000, 50_000, NOW + timedelta(days=1)))
        self.assertFalse(self.cache.is_fresh(41.0, 12.0, 6000, 50_000, NOW + timedelta(days=9)))
        third = FakeHTTP()
        self.run_discovery(third, now=NOW + timedelta(days=1), refresh=True)
        self.assertEqual(third.request_counts["WDQS"], len(GROUPS))

    def test_http_429_stops_queries_and_is_not_reported_as_empty_success(self):
        error = SourceError("HTTP 429. Retry-After: 30 с.", status=429, retry_after=30)
        http = FakeHTTP(error=error)
        result = self.run_discovery(http)
        self.assertEqual(http.request_counts["WDQS"], 1)
        self.assertIn("WDQS", result.errors)
        self.assertIn("429", result.errors["WDQS"])
        self.assertEqual(result.candidates, [])
        self.assertFalse(result.complete)
        self.assertEqual(len(result.failed_groups), len(GROUPS))
        http.pause.assert_not_called()

    def test_stale_cache_is_used_after_failure_but_not_treated_as_complete(self):
        self.run_discovery(FakeHTTP({"landmark": [row("Q1", 41.0, 12.0, 20, "landmark", en="Minor")]}))
        failing = FakeHTTP(error=SourceError("Мережеве з’єднання або таймаут.", network=True))
        result = self.run_discovery(failing, now=NOW + timedelta(days=20))
        self.assertEqual([item.qid for item in result.candidates], ["Q1"])
        self.assertEqual(len(result.stale_groups), len(GROUPS))
        self.assertFalse(result.complete)
        self.assertEqual(failing.request_counts["WDQS"], len(GROUPS))

    def test_only_failed_group_is_requested_again(self):
        http = FakeHTTP()
        http.json = Mock(side_effect=[
            answer(row("Q1", 41.0, 12.0, 50, "landmark", en="Tower")),
            SourceError("HTTP 502.", status=502),
            answer(row("Q2", 41.0, 12.0, 40, "museum", en="Museum")),
            *[answer() for g in GROUPS if not g.nearby][3:],
        ])
        result = self.run_discovery(http, nearby=0)
        self.assertEqual(result.failed_groups, ["heritage"])
        self.assertEqual([item.qid for item in result.candidates], ["Q1", "Q2"])
        retry = FakeHTTP()
        recovered = self.run_discovery(retry, nearby=0)
        self.assertTrue(recovered.complete)
        self.assertEqual(retry.request_count, 1)
        self.assertNotIn("heritage", recovered.cached_groups)
        self.assertEqual([item.qid for item in recovered.candidates], ["Q1", "Q2"])

    def test_malformed_response_is_not_cached_as_empty(self):
        class Broken(FakeHTTP):
            def json(self, method, url, **kwargs):
                self.request_count += 1
                self.request_counts["WDQS"] += 1
                return {"results": {}}

        result = self.run_discovery(Broken())
        self.assertIn("WDQS", result.errors)
        self.assertFalse(self.cache.path(41.0, 12.0).exists())

    def test_requests_respect_http_budget_and_pause_between_queries(self):
        http = FakeHTTP(limit=100)
        self.run_discovery(http)
        self.assertEqual(http.pause.call_count, len(GROUPS) - 1)
        session = Mock()
        session.request.return_value = Mock(status_code=200, headers={}, json=Mock(return_value=answer()))
        limited = TourismHTTP("https://example.invalid/contact", session=session, limit=3, pause=Mock())
        result = discover(limited, 41.0, 12.0, radius=6000, nearby_radius=50_000, cache=None, now=NOW)
        self.assertEqual(session.request.call_count, 3)
        self.assertEqual(result.queries, 3)
        self.assertIn("ліміту 3", result.errors["WDQS"])
        self.assertFalse(result.complete)


class WdqsHTTPTests(unittest.TestCase):
    def client(self, response=None, error=None):
        session = Mock()
        if error:
            session.request.side_effect = error
        else:
            session.request.return_value = response
        return TourismHTTP("https://example.invalid/contact", session=session, pause=Mock()), session

    def search(self, http):
        return discover(http, 41.0, 12.0, radius=6000, nearby_radius=0, cache=None, now=NOW)

    def test_429_with_retry_after_is_not_retried_and_sets_clear_error(self):
        http, session = self.client(Mock(status_code=429, headers={"Retry-After": "30"}, json=Mock()))
        result = self.search(http)
        self.assertEqual(session.request.call_count, 1)
        self.assertIn("Retry-After: 30", result.errors["WDQS"])
        http.pause.assert_not_called()

    def test_temporary_failure_skips_only_one_group_without_retry(self):
        groups = [g for g in GROUPS if not g.nearby]
        success = Mock(status_code=200, headers={}, json=Mock(return_value=answer()))
        for failure in (502, 503, 504, requests.Timeout()):
            with self.subTest(failure=failure):
                http, session = self.client()
                first = Mock(status_code=failure, headers={}) if isinstance(failure, int) else failure
                session.request.side_effect = [first] + [success] * (len(groups) - 1)
                result = self.search(http)
                self.assertEqual(result.failed_groups, ["landmarks"])
                self.assertEqual(list(result.group_counts), [g.name for g in groups[1:]])
                self.assertEqual(session.request.call_count, len(groups))
                self.assertFalse(result.complete)

    def test_request_has_contact_user_agent_and_json_format(self):
        http, session = self.client(Mock(status_code=200, headers={}, json=Mock(return_value=answer())))
        self.search(http)
        call = session.request.call_args
        self.assertEqual(call.args[:2], ("GET", wdqs.ENDPOINT))
        self.assertIn("https://example.invalid/contact", call.kwargs["headers"]["User-Agent"])
        self.assertEqual(call.kwargs["params"]["format"], "json")
        self.assertIn("SELECT", call.kwargs["params"]["query"])
        self.assertEqual(http.request_counts["WDQS"], len([g for g in GROUPS if not g.nearby]))


class LocationTests(unittest.TestCase):
    def test_fourth_level_destination_and_overlapping_old_cache_chains(self):
        localities = [dict(r, geonames_id=1000 + r["id"]) for r in LOCALITIES]
        district = wd_place("Q11", admin=("Brook", "Central Area", "Valmont"), latitude=41.03)
        district.tourism_metadata["admin_geonames_ids"] = [[1005], [], [1001]]
        old = wd_place("Q12", admin=("Quarter", "Brook", "Central Area"), latitude=41.03)
        old.tourism_metadata["admin_geonames_ids"] = [[], [1005], []]
        other = wd_place("Q13", admin=("Quarter", "Brook", "Another Area"), latitude=41.03)
        other.tourism_metadata["admin_geonames_ids"] = [[], [1005], []]
        record = row("Q14", 41.03, 12, 90, "museum", en="Museum", admin=("Quarter", "Brook", "Zone"))
        record["a4geo"] = cell("1001")
        parsed, _ = parse_response(answer(record), GROUPS[0])
        new = candidate_place(Candidate.from_dict(parsed[0].to_dict()), NOW)
        rejected = []
        valid = assign_wikidata_locations([old, new, other, district], CITY, localities, 6000, 50000,
                                          Counter(), rejected)
        self.assertEqual([(p.wikidata_id, p.city_id) for p in valid], [("Q12", 1), ("Q14", 1), ("Q11", 1)])
        self.assertEqual([r[1] for r in rejected], ["Q13"])

    def test_destination_above_geonames_district_wins_inside_city(self):
        localities = [dict(r, geonames_id=1000 + r["id"]) for r in LOCALITIES]
        by_id = wd_place("Q80", admin=("Brook", "Other spelling"), latitude=41.03)
        by_id.tourism_metadata["admin_geonames_ids"] = [[1005], [1001], []]
        by_name = wd_place("Q81", admin=("Brook", "District", "Валмонт"), latitude=41.03)
        verified = assign_wikidata_locations([by_id, by_name], CITY, localities, 6000, 50000, Counter(), [])
        self.assertEqual([(p.city_id, p.distance_m) for p in verified], [(1, None), (1, None)])

    def test_regional_location_keeps_locality_despite_parent_name(self):
        park = wd_place("Q82", admin=("Sorel", "Valmont"), latitude=41.2, longitude=12.1, nearby=True)
        verified, rejected = self.assign(park)
        self.assertEqual(rejected, [])
        self.assertEqual(verified[0].city_id, 2)
        self.assertGreater(verified[0].distance_m, 20000)

    def test_admin_id_survives_cache_and_resolves_ambiguous_name(self):
        group = next(g for g in GROUPS if g.name == "nearby_entertainment")
        record = row("Q70", 41.025, 12.025, 90, "amusement", en="World Park", admin=("Twin",))
        record["a1geo"] = cell("1004")
        parsed, _ = parse_response(answer(record), group)
        park = candidate_place(Candidate.from_dict(parsed[0].to_dict()), NOW)
        localities = [dict(r, geonames_id=1000 + r["id"]) for r in LOCALITIES]
        verified = assign_wikidata_locations([park], CITY, localities, 6000, 50000, Counter(), [])
        self.assertEqual([p.city_id for p in verified], [4])
        self.assertGreater(park.distance_m, 0)

    def test_only_clear_coordinate_advantage_resolves_name_collision(self):
        near = wd_place("Q73", admin=("Twin",), latitude=41.0201, longitude=12.02, nearby=True)
        uncertain = wd_place("Q74", admin=("Twin",), latitude=41.0249, longitude=12.025, nearby=True)
        verified, rejected = self.assign(near, uncertain)
        self.assertEqual([p.city_id for p in verified], [3])
        self.assertIn("неоднозначний", rejected[0][2])

    def assign(self, *places, nearby=50_000):
        counts, rejected = Counter(), []
        verified = assign_wikidata_locations(list(places), CITY, LOCALITIES, 6000, nearby, counts, rejected)
        return verified, rejected

    def test_city_is_resolved_from_admin_names_in_either_language(self):
        english = wd_place("Q1", admin=("District", "Valmont"))
        ukrainian = candidate("Q2", name="Tower", admin=("Валмонт",))
        verified, rejected = self.assign(english, candidate_place(ukrainian, NOW))
        self.assertEqual([p.city_id for p in verified], [1, 1])
        self.assertEqual(rejected, [])
        self.assertTrue(all(p.distance_m is None for p in verified))

    def test_nearby_place_gets_actual_city_and_distance(self):
        park = wd_place("Q3", hint="amusement", name="Fun Park", admin=("Sorel",), latitude=41.2, longitude=12.1,
                        nearby=True)
        verified, _ = self.assign(park)
        self.assertEqual(verified[0].city_id, 2)
        self.assertTrue(20_000 < verified[0].distance_m < 30_000)
        self.assertEqual(verified[0].tourism_metadata["city"], "Sorel")

    def test_ambiguous_wrong_country_missing_admin_and_far_places_are_rejected_with_reasons(self):
        ambiguous = wd_place("Q4", admin=("Twin",), latitude=41.025, longitude=12.025)
        foreign = candidate("Q5")
        foreign.countries = {"fr"}
        no_admin = wd_place("Q6", admin=())
        unknown = wd_place("Q7", admin=("Nowhere",))
        outside = wd_place("Q8", admin=("Valmont",), latitude=41.5, longitude=12.0)
        local_other_city = wd_place("Q9", admin=("Brook",), latitude=41.03, longitude=12.0, nearby=False)
        verified, rejected = self.assign(ambiguous, candidate_place(foreign, NOW), no_admin, unknown, outside,
                                         local_other_city)
        self.assertEqual(verified, [])
        reasons = {identifier: reason for _, identifier, reason in rejected}
        self.assertIn("неоднозначний", reasons["Q4"])
        self.assertIn("країна", reasons["Q5"])
        self.assertIn("адміністративної належності", reasons["Q6"])
        self.assertIn("не знайдено", reasons["Q7"])
        self.assertIn("радіус", reasons["Q8"])
        self.assertIn("поза режимом виїздів", reasons["Q9"])


class MergeTests(unittest.TestCase):
    def merge(self, discovered, cached=()):
        counts = Counter()
        return merge_discovery(list(discovered), list(cached), NOW, counts), counts

    def verified(self, *places):
        for place in places:
            place.city_id = 1
        return places

    def test_same_qid_merges_even_when_coordinates_differ_and_keeps_existing_identity(self):
        geo = geo_place(1, "Old Tower", 41.0, 12.0, qid="Q10")
        wd, = self.verified(wd_place("Q10", latitude=41.008, longitude=12.0))
        merged, counts = self.merge([geo, wd])
        self.assertEqual([p.external_id for p in merged], ["node:1"])
        self.assertEqual(counts["wikidata_matched"], 1)
        self.assertTrue(merged[0].tourism_metadata["heritage"])
        self.assertEqual(merged[0].tourism_metadata["sitelinks"], 50)

    def test_different_qids_are_never_merged_by_proximity(self):
        museum = wd_place("Q20", hint="museum", name="Valdoria Museum")
        palace = wd_place("Q21", hint="palace", name="Valdoria Palace", latitude=41.0003)
        merged, counts = self.merge(self.verified(museum, palace))
        self.assertEqual(sorted(p.wikidata_id for p in merged), ["Q20", "Q21"])
        self.assertEqual(counts["duplicates"], 0)

    def test_name_match_without_qid_adopts_wikidata_when_type_is_compatible(self):
        geo = geo_place(2, "Old Tower", 41.0005, 12.0, categories={1})
        wd, = self.verified(wd_place("Q30", name="Old Tower"))
        merged, counts = self.merge([geo, wd])
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0].external_id, merged[0].wikidata_id), ("node:2", "Q30"))
        self.assertEqual(counts["wikidata_matched"], 1)

    def test_name_match_is_rejected_for_other_type_distance_or_existing_qid(self):
        wd = self.verified(wd_place("Q31", hint="museum", name="Old Tower"))
        cafe = geo_place(3, "Old Tower", 41.0, 12.0, tags={"amenity": "restaurant"}, categories={5})
        far = geo_place(4, "Old Tower", 41.01, 12.0, tags={"historic": "monument"})
        other_qid = geo_place(5, "Old Tower", 41.0, 12.0, qid="Q99", tags={"tourism": "museum"})
        for neighbour in (cafe, far, other_qid):
            merged, _ = self.merge([neighbour, *wd])
            self.assertEqual(len(merged), 2, neighbour.external_id)

    def test_reimport_is_idempotent_and_keeps_identifiers(self):
        def fresh():
            return list(self.verified(wd_place("Q40", name="One"), wd_place("Q41", name="Two", latitude=41.01)))

        first, _ = self.merge(fresh())
        saved = [(p.external_id, p.wikidata_id) for p in first]
        second, counts = self.merge(fresh(), cached=first)
        self.assertEqual(sorted((p.external_id, p.wikidata_id) for p in second), sorted(saved))
        self.assertEqual(len(second), 2)
        self.assertEqual(saved, [(f"wd:{p.wikidata_id}", p.wikidata_id) for p in first])

    def test_geoapify_without_qid_is_not_lost_when_wikidata_has_other_entity(self):
        geo = geo_place(6, "Corner Cafe", 41.0, 12.0, tags={"amenity": "cafe"}, categories={5})
        merged, _ = self.merge([geo, *self.verified(wd_place("Q50"))])
        self.assertEqual(len(merged), 2)


def amusement(**metadata):
    return {"name": "Fun Park", "wikidata_id": "Q1", "wikipedia": "https://en.wikipedia.org/wiki/Fun_Park",
            "tourism_metadata": {"wd_type": "amusement", "sitelinks": 45, "heritage": False, **metadata},
            "categories": {6}}


class QualityTests(unittest.TestCase):
    def test_government_sites_and_descriptions_limit_palace_to_exterior(self):
        for fields in (dict(website_url="https://www.senate.example/visit"),
                       dict(website_url="https://info.gouv.example/"),
                       dict(description="Seat of the national parliament")):
            site = {"name": "West Palace", "tourism_metadata": {"wd_type": "palace", "heritage": True,
                                                                 "sitelinks": 100}, **fields}
            self.assertEqual(assess(site).kind, "building")
            self.assertNotEqual(assess(site).tier, 1)
            site["tourism_metadata"]["heritage"] = False
            self.assertIsNone(assess(site).tier)

    def test_old_park_metadata_and_missing_operation_signals(self):
        for description in ("former amusement park", "колишній парк розваг", "ancien parc d’attractions"):
            self.assertIsNone(assess({**amusement(ended=False), "description": description}).tier)
        self.assertIsNone(assess(amusement(sitelinks=4, ended=False)).tier)
        self.assertIsNotNone(assess({**amusement(sitelinks=4), "opening_hours": "10:00-19:00"}).tier)

    def test_english_lifecycle_evidence_is_preserved_with_localized_description(self):
        entity = {"descriptions": {"uk": {"value": "парк"}, "en": {"value": "former amusement park"}}}
        self.assertTrue(parse_entity(entity)["ended"])
        claim = {"mainsnak": {"snaktype": "value", "datavalue": {"value": {"time": "+1980-00-00T00:00:00Z"}}}}
        self.assertTrue(parse_entity({"claims": {"P582": [claim]}})["ended"])

    def test_care_homes_hospitals_and_ordinary_town_halls_get_no_tier(self):
        for name, tags in (("Château Les Tilleuls", {"amenity": "nursing_home"}), ("EHPAD Les Roses", {}),
                           ("Mairie de Sorel", {}), ("Hospital of Valmont", {}),
                           ("Sunset Home", {"building": "castle", "amenity": "social_facility"})):
            result = rated(name, tags=tags, categories=["tourism.sights.castle"])
            self.assertIsNone(result.tier, name)
            self.assertEqual(result.kind, "institution", name)

    def test_historic_institution_building_is_exterior_only_and_never_tier_one_by_popularity(self):
        row = {"name": "National Assembly", "wikidata_id": "Q1", "wikipedia": "https://en.wikipedia.org/wiki/A",
               "tourism_metadata": {"heritage": True, "languages": 80}, "categories": {1},
               "popularity_views": 5_000_000, "popularity_updated_at": NOW}
        result = assess(row, NOW)
        self.assertEqual(result.kind, "building")
        self.assertEqual(result.tier, 2)
        self.assertIsNone(result.views)

    def test_swimming_pools_and_sports_objects_are_not_amusement_or_full_day(self):
        for name, tags in (("Piscine municipale", {"leisure": "water_park"}),
                           ("City Swimming Pool", {"leisure": "swimming_pool"}),
                           ("Valmont Sports Centre", {"leisure": "sports_centre"}),
                           ("Ferme du Lac", {}), ("Stadium North", {"leisure": "stadium"})):
            result = rated(name, tags=tags, categories=["entertainment.water_park"])
            self.assertEqual(result.kind, "local_leisure", name)
            self.assertIsNone(result.tier, name)

    def test_amusement_kinds_are_distinct(self):
        theme = assess(amusement(), NOW)
        self.assertEqual((theme.kind, theme.tier), ("amusement", 1))
        water = assess({**amusement(wd_type=None, tags={"leisure": "water_park"}, sitelinks=12),
                        "name": "Aqua Splash Water Park"}, NOW)
        self.assertEqual(water.kind, "water_park")
        self.assertIn(water.tier, (2, 3))
        small = assess({"name": "Corner Fair", "tourism_metadata": {"tags": {"tourism": "theme_park"}},
                        "categories": {6}}, NOW)
        self.assertEqual(small.kind, "small_amusement")
        self.assertIsNone(small.tier)
        modest = assess(amusement(sitelinks=3), NOW)
        self.assertEqual(modest.kind, "small_amusement")
        self.assertNotEqual(modest.tier, 1)

    def test_major_monument_can_be_a_city_symbol_but_small_monument_cannot(self):
        arch = assess({"name": "Victory Arch", "wikidata_id": "Q2",
                       "wikipedia": "https://en.wikipedia.org/wiki/Arch",
                       "tourism_metadata": {"wd_type": "landmark", "sitelinks": 110, "heritage": True},
                       "categories": {1}}, NOW)
        self.assertEqual((arch.kind, arch.tier), ("landmark", 1))
        ocr = rated("Statue of a Poet", tags={"historic": "memorial"})
        self.assertIn(ocr.kind, {"monument"})
        self.assertIsNone(ocr.tier)

    def test_pageviews_alone_do_not_create_tier_one_and_photo_is_ignored(self):
        base = {"name": "Central Park", "wikidata_id": "Q3", "wikipedia": "https://en.wikipedia.org/wiki/P",
                "tourism_metadata": {"tags": {"leisure": "park"}}, "categories": {4},
                "popularity_views": 3_000_000, "popularity_updated_at": NOW}
        without = assess(base, NOW)
        with_photo = assess({**base, "image_url": "https://example.invalid/a.jpg"}, NOW)
        self.assertEqual((without.tier, without.score), (with_photo.tier, with_photo.score))
        self.assertNotEqual(without.tier, 1)

    def test_unknown_popularity_is_neutral_not_zero(self):
        unknown = rated("Old Tower", "Q4", sitelinks=20)
        known_zero = assess({"name": "Old Tower", "wikidata_id": "Q4", "wikipedia": "https://en.wikipedia.org/wiki/T",
                             "tourism_metadata": {"sitelinks": 20}, "categories": {1},
                             "popularity_views": 0, "popularity_updated_at": NOW}, NOW)
        self.assertEqual(unknown.parts["перегляди"], 4)
        self.assertEqual(known_zero.parts["перегляди"], 0)

    def test_enrichment_potential_does_not_depend_on_low_score(self):
        unknown = {"name": "Old Gate", "wikidata_id": "Q5", "tourism_metadata": {"tags": {"historic": "monument"}},
                   "categories": {1}, "pageviews_checked_at": None}
        plain = {"name": "Old Gate", "wikidata_id": None, "tourism_metadata": {}, "categories": {1},
                 "pageviews_checked_at": None}
        shop = {"name": "Gift Shop", "wikidata_id": "Q6", "tourism_metadata": {"sitelinks": 2}, "categories": {7},
                "pageviews_checked_at": None}
        self.assertGreater(enrichment_potential(unknown), enrichment_potential(plain))
        self.assertGreater(enrichment_potential(unknown), enrichment_potential(shop))
        self.assertLess(assess(unknown, NOW).score, 20)


class EnrichmentQueueTests(unittest.TestCase):
    def test_low_score_place_with_unknown_metadata_gets_pageviews_before_complete_cards(self):
        article = "https://en.wikipedia.org/wiki/{}"
        complete = Place("node:1", "node", "Green Park", 41.0, 12.0, {4}, wikidata_id="Q1",
                         wikipedia=article.format("Green_Park"), discovery_source="geoapify",
                         tourism_metadata={"tags": {"leisure": "park"}, "languages": 5},
                         description="A park")
        unknown = Place("node:2", "node", "Old Gate", 41.0, 12.0, {1}, wikidata_id="Q2",
                        wikipedia=article.format("Old_Gate"), discovery_source="geoapify",
                        tourism_metadata={"tags": {"historic": "monument"}})
        self.assertGreater(assess(complete, NOW).score, assess(unknown, NOW).score)
        report = ImportReport(now=NOW)
        http = Mock(remaining_requests=20)
        with patch("services.place_service.fetch_views", return_value=1234) as views:
            update_views(http, [complete, unknown], NOW, report, 1, 0)
        views.assert_called_once()
        self.assertEqual(views.call_args.args[1], "Old_Gate")
        self.assertEqual(unknown.popularity_views, 1234)
        self.assertIsNone(complete.popularity_views)
        self.assertEqual(report.pageviews_status["node:1"], "поза лімітом кандидатів")


class CollectPlacesTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = DiscoveryCache(self.directory.name)
        self.rows = {
            "amusement": [row("Q100", 41.2, 12.1, 48, "amusement", en="Wonder Park", admin=("Sorel",),
                              enwiki="https://en.wikipedia.org/wiki/Wonder_Park")],
            "landmark": [row("Q101", 41.001, 12.001, 90, "landmark", uk="Велика арка", en="Grand Arch",
                             heritage=True, enwiki="https://en.wikipedia.org/wiki/Grand_Arch"),
                         row("Q102", 41.0, 12.0, 30, "landmark", en="Border Tower", admin=("Nowhere",)),
                         row("Q103", 41.0, 12.0, 30, "landmark", en="Foreign Tower", country="FR")],
        }

    def collect(self, http, cached=(), **options):
        with patch("services.place_service.fetch_geoapify") as geoapify, \
                patch("services.place_service.fetch_views", return_value=None):
            report = collect_places(http, 41.0, 12.0, list(cached), now=NOW, enrich_only=True, progressive=True,
                                    country="IT", city=CITY, localities=LOCALITIES, nearby_radius=50_000,
                                    wikidata=self.cache, **options)
        geoapify.assert_not_called()
        return report

    def test_wikidata_only_run_finds_symbol_and_regional_theme_park_without_geoapify(self):
        http = FakeHTTP(self.rows)
        report = self.collect(http)
        names = {p.wikidata_id: p for p in report.places}
        self.assertEqual(set(names), {"Q100", "Q101"})
        arch = assess(names["Q101"], NOW)
        park = assess(names["Q100"], NOW)
        self.assertEqual((arch.kind, arch.tier), ("landmark", 1))
        self.assertEqual((park.kind, park.tier), ("amusement", 1))
        self.assertEqual((names["Q101"].city_id, names["Q101"].distance_m), (1, None))
        self.assertEqual(names["Q100"].city_id, 2)
        self.assertGreater(names["Q100"].distance_m, 20_000)
        self.assertEqual(names["Q101"].name, "Велика арка")
        self.assertEqual({reason for _, _, reason in report.rejected if reason}, {
            "населений пункт не знайдено у довіднику GeoNames", "країна не збігається або не вказана"})
        self.assertEqual(report.requests_by_service["WDQS"], len(GROUPS))
        self.assertEqual(report.wikidata_new, 2)

    def test_wikipedia_link_from_discovery_lets_pageviews_run_immediately(self):
        report = self.collect(FakeHTTP(self.rows))
        self.assertTrue(all(p.pageviews_checked_at == NOW for p in report.places))

    def test_second_run_uses_cache_and_keeps_places_when_wikidata_fails(self):
        first = self.collect(FakeHTTP(self.rows))
        saved = first.places
        second_http = FakeHTTP(error=SourceError("HTTP 429.", status=429))
        second = self.collect(second_http, cached=saved, wikidata_refresh=True)
        self.assertIn("WDQS", second.errors)
        self.assertEqual({p.wikidata_id for p in second.places}, {"Q100", "Q101"})
        self.assertEqual(second_http.request_counts["WDQS"], 1)
        third_http = FakeHTTP()
        third = self.collect(third_http, cached=saved)
        self.assertEqual(third_http.request_counts["WDQS"], 0)
        self.assertEqual({p.wikidata_id for p in third.places}, {"Q100", "Q101"})
        self.assertFalse(third.errors)

    def test_diagnostic_report_lists_all_theme_parks_and_groups(self):
        report = self.collect(FakeHTTP(self.rows))
        output = StringIO()
        with redirect_stdout(output):
            print_report(report, "geoapify")
        text = output.getvalue()
        self.assertIn("Джерело пошуку: WDQS.", text)
        self.assertNotIn("Джерело пошуку: Geoapify.", text)
        self.assertIn("Wikidata Query Service:", text)
        self.assertIn("Усі знайдені парки розваг незалежно від позиції (1)", text)
        self.assertIn("Wonder Park", text)
        self.assertIn("Група entertainment", text)
        self.assertIn("WDQS:", text)
        self.assertIn("населений пункт не знайдено", text)

    def test_wdqs_cached_matches_are_not_new_or_double_counted(self):
        first = self.collect(FakeHTTP(self.rows))
        first.places[0].external_id = "node:123"
        second = self.collect(FakeHTTP(), cached=first.places)
        self.assertEqual((second.wikidata_new, second.wikidata_matched), (0, 2))
        self.assertEqual(second.counts["geoapify_credits"], 0)
        self.assertEqual(second.wikidata.queries, 0)

    def test_cached_park_without_status_is_rechecked_once(self):
        original = self.collect(FakeHTTP(self.rows))
        park = next(p for p in original.places if p.wikidata_id == "Q100")
        park.wikidata_checked_at = NOW
        entity = {"descriptions": {"en": {"value": "former amusement park"}}}
        with patch("services.place_service.fetch_entities", return_value={"Q100": parse_entity(
                entity, include_languages=True)}) as lookup:
            updated = self.collect(FakeHTTP(), cached=original.places)
            again = self.collect(FakeHTTP(), cached=updated.places)
        lookup.assert_called_once()
        self.assertIsNone(assess(next(p for p in again.places if p.wikidata_id == "Q100"), NOW).tier)

    def test_geoapify_enrich_only_without_wikidata_still_works(self):
        with patch("services.place_service.fetch_views", return_value=None):
            report = collect_places(FakeHTTP(), 41.0, 12.0, [], now=NOW, enrich_only=True, progressive=True,
                                    country="IT")
        self.assertIsNone(report.wikidata)


def tower(number, latitude, longitude, **overrides):
    metadata = {"heritage": True, "languages": 80, "tags": {"tourism": "attraction"}}
    data = itinerary_place(number, 1, latitude, longitude, wikidata_id=f"Q{number}",
                           wikipedia="https://en.wikipedia.org/wiki/T", tourism_metadata=metadata)
    return {**data, **overrides}


def small_park(number, latitude, longitude):
    return itinerary_place(number, 4, latitude, longitude, tourism_metadata={})


def theme_park(number=900, **overrides):
    data = itinerary_place(number, 6, 49.12, 2.35, wikidata_id="Q900",
                           wikipedia="https://en.wikipedia.org/wiki/Park",
                           tourism_metadata={"wd_type": "amusement", "sitelinks": 60, "heritage": False})
    data.update(name="World Adventure", city_id=2, nearby_for=1, distance_m=30_000)
    return {**data, **overrides}


class PlanningTests(unittest.TestCase):
    def test_nearby_parks_with_same_official_complex_do_not_repeat(self):
        data = snapshot(category_ids=[6], budget=Decimal(3000))
        whole = theme_park(900, name="Fun World", website_url="https://www.funworld.example/")
        part = theme_park(901, wikidata_id="Q901", name="Island", website_url="https://funworld.example/sea")
        other = theme_park(902, wikidata_id="Q902", name="Adventure", website_url="https://funworld.example/")
        part["tourism_metadata"]["sitelinks"] = 200
        distant = theme_park(903, wikidata_id="Q903", name="Fun World", latitude=49.05,
                             website_url="https://www.funworld.example/")
        data["places"] = [whole, part, other, distant]
        ids = [v.place["id"] for v in generate(data).visits]
        self.assertIn(903, ids)
        self.assertEqual(len(ids), 2)

    def test_complex_and_component_are_one_visit_across_days(self):
        for prop in ("P361", "P527"):
            with self.subTest(prop=prop):
                data = snapshot(category_ids=[6])
                park = theme_park()
                ride = theme_park(901, wikidata_id="Q901", name="Sky Adventure", latitude=49.121)
                target, linked = (ride, park) if prop == "P361" else (park, ride)
                value = {"id": linked["wikidata_id"]}
                claim = {"mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}
                metadata = parse_entity({"claims": {prop: [claim]}})
                target["tourism_metadata"].update(metadata)
                data["places"] = [ride, park]
                self.assertEqual([v.place["id"] for v in generate(data).visits], [900])

    def test_shared_ticket_portal_does_not_combine_neighbouring_parks(self):
        data = snapshot(category_ids=[6], budget=Decimal(3000))
        data["places"] = [
            theme_park(900, name="Fun World", website_url="https://tickets.example/"),
            theme_park(901, wikidata_id="Q901", name="Island", latitude=49.121,
                       website_url="https://tickets.example/island"),
        ]
        self.assertEqual({v.place["id"] for v in generate(data).visits}, {900, 901})

    def test_independent_parks_and_available_component_remain_eligible(self):
        data = snapshot(category_ids=[6], budget=Decimal(3000))
        park = theme_park()
        ride = theme_park(901, wikidata_id="Q901", name="Sky Adventure", latitude=49.121)
        data["places"] = [park, ride]
        self.assertEqual({v.place["id"] for v in generate(data).visits}, {900, 901})
        park["opening_hours"] = "Mo-Su off"
        ride["tourism_metadata"]["part_of"] = ["Q900"]
        self.assertEqual([v.place["id"] for v in generate(data).visits], [901])

    def test_ended_places_never_enter_plan_even_with_heritage(self):
        data = snapshot()
        data["places"] = [tower(i, 48.85, 2.35, description=description) for i, description in
                          enumerate(("Зруйнований палац", "Permanently closed museum", "Більше не існує"), 1)]
        record = row("Q75", 48.85, 2.35, 100, "landmark", en="Tower", heritage=True)
        record["ended"] = cell("true")
        items, _ = parse_response(answer(record), GROUPS[0])
        metadata = candidate_place(Candidate.from_dict(items[0].to_dict()), NOW).tourism_metadata
        data["places"].append(tower(4, 48.85, 2.35, tourism_metadata=metadata))
        self.assertFalse(generate(data).visits)

    def test_official_residence_only_as_historic_exterior(self):
        data = snapshot()
        record = row("Q76", 48.85, 2.35, 100, "palace", en="Palace", heritage=True)
        record["residence"] = cell("true")
        items, _ = parse_response(answer(record), GROUPS[0])
        metadata = candidate_place(items[0], NOW).tourism_metadata
        data["places"] = [tower(1, 48.85, 2.35, tourism_metadata=metadata),
                          tower(2, 48.85, 2.35, description="Офіційна резиденція президента",
                                tourism_metadata={"wd_type": "palace", "sitelinks": 80})]
        visits = generate(data).visits
        self.assertEqual([(v.place["id"], v.kind) for v in visits], [(1, "building")])
        self.assertIn("ззовні", " ".join(visits[0].notes))

    def test_closure_dates_from_wikidata(self):
        for prop in ("P576", "P3999"):
            for year, ended in ((2000, True), (2999, False)):
                value = {"time": f"+{year}-01-01T00:00:00Z"}
                claim = {"mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}
                self.assertEqual(parse_entity({"claims": {prop: [claim]}}).get("ended", False), ended)

    def test_tier_one_places_are_planned_in_first_days_before_nearby_minor_places(self):
        data = snapshot()
        data["places"] = [small_park(100 + index, 48.85 + index * 0.001, 2.35) for index in range(8)]
        data["places"] += [tower(1, 48.85, 2.35), tower(2, 48.87, 2.35), tower(3, 48.89, 2.36)]
        plan = generate(data)
        days = {visit.place["id"]: visit.day for visit in plan.visits}
        first_tier_three = min((day for identifier, day in days.items() if identifier >= 100), default=99)
        for identifier in (1, 2, 3):
            self.assertIn(identifier, days)
            self.assertLessEqual(days[identifier], 2)
        self.assertLessEqual(max(days[i] for i in (1, 2, 3)), first_tier_three + 1)
        first_day = [v for v in plan.visits if v.day == 1]
        self.assertTrue(first_day and first_day[0].place["id"] in (1, 2, 3))
        self.assertTrue(all("Tier 1" in " ".join(v.notes) for v in plan.visits if v.place["id"] in (1, 2, 3)))

    def test_theme_park_takes_most_of_a_day_with_travel_and_estimated_cost(self):
        data = snapshot(category_ids=[6])
        data["places"] = [theme_park(), tower(1, 48.85, 2.35)]
        plan = generate(data)
        park = [v for v in plan.visits if v.place["id"] == 900]
        self.assertEqual(len(park), 1)
        self.assertGreaterEqual(park[0].duration, 300)
        self.assertEqual([v for v in plan.visits if v.day == park[0].day], park)
        self.assertEqual(park[0].cost.state, "орієнтовно")
        self.assertIn("Вхід: орієнтовно", park[0].cost.note)
        self.assertTrue(any("Зворотна дорога" in note for note in park[0].notes))

    def test_theme_park_is_skipped_when_time_is_not_enough(self):
        data = snapshot(category_ids=[6])
        trip = data["trip"]
        start = datetime.combine(START, datetime.min.time()).replace(hour=14)
        result = schedule(trip, [theme_park()], start, start.replace(hour=18), trip, Decimal(500))
        self.assertEqual(result.visits, [])

    def test_theme_park_needs_entertainment_interest_and_respects_pets(self):
        data = snapshot(category_ids=[1])
        candidates, _, exclusions = make_candidates(data["trip"], [theme_park()])
        self.assertEqual(candidates, {})
        data = snapshot(category_ids=[6], has_pets=True)
        candidates, _, _ = make_candidates(data["trip"], [theme_park(pet_friendly=False)])
        self.assertEqual(candidates, {})

    def test_museum_and_palace_with_shared_name_are_one_visit_chosen_by_interest(self):
        museum = named(itinerary_place(1, 3, 48.8500, 2.3500), "Valdoria Museum", category_ids=[1, 3])
        palace = named(itinerary_place(2, 1, 48.8503, 2.3500), "Valdoria Palace")
        trip = snapshot(category_ids=[1])["trip"]
        candidates, _, exclusions = make_candidates(trip, [museum, palace])
        self.assertEqual(list(candidates), [2])
        self.assertEqual(sum(exclusions.values()), 1)

    def test_similar_prefix_or_distance_does_not_merge_different_sites(self):
        trip = snapshot()["trip"]
        for first, second in ((("Lumiere Museum", 48.8500), ("Lumina Palace", 48.8503)),
                              (("Valdoria Museum", 48.8500), ("Valdoria Palace", 48.8600))):
            museum = named(itinerary_place(1, 3, first[1], 2.35), first[0])
            palace = named(itinerary_place(2, 1, second[1], 2.35), second[0])
            candidates, _, _ = make_candidates(trip, [museum, palace])
            self.assertEqual(sorted(candidates), [1, 2], first[0])


if __name__ == "__main__":
    unittest.main()
