from collections import Counter
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import os
from pathlib import Path
import unittest
from unittest.mock import Mock

import psycopg
import requests

from repositories.place_repository import PlaceRepository
from scripts.import_places import print_report
from services.overpass_service import (
    CATEGORY_TAGS, DEFAULT_ENDPOINTS, Place, build_queries, endpoint_pair, fetch_places,
    osm_place, probe_overpass,
)
from services.pageviews_service import english_article, fetch_views, previous_months
from services.place_service import ImportReport, collect_places, merge_discovery, route_rank
from services.wikidata_discovery_service import Candidate, candidate_place
from services.tourism_http import REQUEST_LIMIT, SourceError, TourismHTTP
from services.wikidata_service import ImageDiagnostics, fetch_entities, fetch_images, parse_image


NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)


def element(kind="node", number=42, **tags):
    point = {"lat": 48.85, "lon": 2.35}
    return {
        "type": kind, "id": number, "tags": {"name": "Test place", "tourism": "attraction", **tags},
        **(point if kind == "node" else {"center": point}),
    }


def place(number=1, kind="node", **options):
    return Place(f"{kind}:{number}", kind, "Test place", 48.85, 2.35, **options)


def overpass_group(*elements, sections=4, total=None):
    def count(amount):
        return {"type": "count", "tags": {"total": str(amount)}}

    return {"elements": [*elements, count(len(elements) if total is None else total),
                         *(count(0) for _ in range(sections - 1))]}


def overpass_search(*elements):
    return [overpass_group(*elements), overpass_group(), overpass_group(), overpass_group(sections=3)]


def reply(status=200, body=None, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return Mock(status_code=status, headers=headers, json=Mock(return_value=body))


def entity_claim(value, rank="normal"):
    return {"rank": rank, "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}


def image_page():
    return {"title": "File:Photo.jpg", "imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/example.jpg", "mime": "image/jpeg",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Photo.jpg",
        "extmetadata": {
            "Artist": {"value": "<a>Test &amp; Author</a>"},
            "LicenseShortName": {"value": "CC BY-SA 4.0"},
            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"},
        },
    }]}


class OverpassTests(unittest.TestCase):
    def test_query_is_bounded_and_covers_categories(self):
        queries = list(build_queries(48.8566, 2.3522))
        self.assertEqual(len(queries), 4)
        for _, query, limits in queries:
            self.assertIn("(around:4000,48.856600,2.352200)", query)
            self.assertEqual(query.count("out body center 45"), len(limits))
            self.assertEqual(query.count("out count;"), len(limits))
            self.assertNotIn("geocodeArea", query)
        self.assertIn('^(wikidata|wikipedia)$', queries[0][1])
        self.assertEqual(sum(len(limits) for _, _, limits in queries[1:]), 11)
        for number, tags in enumerate((
            {"tourism": "attraction"}, {"historic": "castle"}, {"tourism": "museum"},
            {"leisure": "park"}, {"amenity": "restaurant"}, {"tourism": "zoo"},
            {"shop": "gift"}, {"natural": "beach"}, {"tourism": "viewpoint"},
            {"route": "hiking"}, {"amenity": "nightclub"},
        ), 1):
            with self.subTest(category=number):
                self.assertIn(number, osm_place(element(**tags)).categories)
        self.assertEqual(set(CATEGORY_TAGS), set(range(1, 12)))
        for coordinates in ((float("nan"), 0), (0, 181), ("0", 0)):
            with self.assertRaises(ValueError):
                list(build_queries(*coordinates))

    def test_osm_types_fields_and_filtering(self):
        for kind in ("node", "way", "relation"):
            item = osm_place(element(kind, historic="castle", fee="no", wikidata="Q24",
                                     wikipedia="en:Example place", amenity="cafe",
                                     **{"name:uk": "Місце", "addr:street": "Street",
                                        "addr:housenumber": "8", "opening_hours": "24/7"}))
            self.assertEqual(item.external_id, f"{kind}:42")
            self.assertEqual(item.name, "Місце")
            self.assertEqual(item.categories, {1, 2, 5})
            self.assertEqual((item.latitude, item.longitude), (48.85, 2.35))
            self.assertEqual((item.address, item.opening_hours, item.fee), ("Street 8", "24/7", "no"))
            self.assertEqual(english_article(item.wikipedia), "Example_place")
        self.assertIsNotNone(osm_place(element(amenity="restaurant")))
        self.assertIsNone(osm_place(element(access="private")))
        self.assertIsNone(osm_place(element(tourism="hotel")))
        self.assertIsNone(osm_place(element() | {"lat": float("inf")}))
        self.assertIsNone(osm_place(element("way") | {"center": None}))
        self.assertIsNone(osm_place(element() | {"tags": {"tourism": "attraction"}}))

    def test_duplicate_and_partial_overpass_response(self):
        http = Mock()
        http.json.side_effect = overpass_search(element(), element(), element("way"), None)
        places, counts = fetch_places(http, 48, 2)
        self.assertEqual(len(places), 2)
        self.assertEqual((counts["duplicates"], counts["skipped"]), (1, 1))
        http.json.side_effect = [{"remark": "timeout", "elements": [element()]}]
        with self.assertRaises(SourceError):
            fetch_places(http, 48, 2)

    def test_counts_detect_truncation_and_report_limits(self):
        items = [element(number=index) for index in range(1, 46)]
        http = Mock()
        http.json.side_effect = [overpass_group(*items, total=46), *overpass_search()[1:]]
        places, counts = fetch_places(http, 48, 2)
        self.assertEqual(len(places), 45)
        self.assertEqual(counts["capped"], 1)
        for body in ({"elements": [element()]}, overpass_group(element(), total=2)):
            http.json.side_effect = [overpass_group(element()), body]
            with self.assertRaisesRegex(SourceError, "неповну вибірку"):
                fetch_places(http, 48, 2)

    def test_probe_reports_502_and_switches_after_retry(self):
        session = Mock()
        session.request.side_effect = [
            reply(502, retry_after="3"), reply(502), reply(body=overpass_group(sections=1)),
        ]
        pause = Mock()
        http = TourismHTTP("test@example.com", session=session, pause=pause)
        self.assertEqual(probe_overpass(http, 48.8566, 2.3522), 0)
        self.assertEqual([attempt.status for attempt in http.overpass_attempts], [502, 502, 200])
        self.assertEqual([attempt.url for attempt in http.overpass_attempts],
                         [DEFAULT_ENDPOINTS[0], DEFAULT_ENDPOINTS[0], DEFAULT_ENDPOINTS[1]])
        self.assertTrue(all(attempt.seconds >= 0 for attempt in http.overpass_attempts))
        self.assertEqual([call.args for call in pause.call_args_list], [(3,), (1,)])
        call = session.request.call_args
        self.assertEqual(call.args[0], "POST")
        self.assertEqual(call.kwargs["timeout"], (5, 12))
        self.assertIn("node(around:25,48.856600,2.352200);out ids 1;", call.kwargs["data"]["data"])
        self.assertNotIn("test@example.com", call.kwargs["headers"]["User-Agent"])

    def test_successful_fallback_stays_active_for_remaining_groups(self):
        session = Mock()
        session.request.side_effect = [
            reply(502), reply(504),
            *(reply(body=body) for body in overpass_search(element())),
        ]
        http = TourismHTTP("test@example.com", session=session, pause=Mock())
        places, _ = fetch_places(http, 48, 2)
        self.assertEqual(len(places), 1)
        self.assertEqual([attempt.url for attempt in http.overpass_attempts],
                         [DEFAULT_ENDPOINTS[0]] * 2 + [DEFAULT_ENDPOINTS[1]] * 4)

    def test_blocked_or_retry_after_too_long_never_switches(self):
        for status, retry_after in ((429, "3"), (403, None), (503, "60")):
            with self.subTest(status=status):
                session = Mock()
                session.request.return_value = reply(status, retry_after=retry_after)
                http = TourismHTTP("test@example.com", session=session, pause=Mock())
                with self.assertRaisesRegex(SourceError, f"HTTP {status}"):
                    probe_overpass(http, 48, 2)
                self.assertEqual(http.request_count, 1)
                self.assertEqual(session.request.call_args.args[1], DEFAULT_ENDPOINTS[0])

    def test_endpoint_configuration(self):
        custom = "https://overpass.example.com/api/interpreter"
        self.assertEqual(endpoint_pair(custom, custom), (custom,))
        for unsafe in ("http://overpass.example.com/api/interpreter",
                       "https://overpass.example.com/api/interpreter?token=secret",
                       "https://user@overpass.example.com/api/interpreter"):
            with self.assertRaises(ValueError):
                endpoint_pair(unsafe, custom)

    def test_overpass_rejects_html_with_http_200(self):
        session = Mock()
        session.request.return_value = Mock(
            status_code=200, headers={"Content-Type": "text/html; charset=utf-8"},
            json=Mock(side_effect=ValueError),
        )
        http = TourismHTTP("test@example.com", session=session, pause=Mock())
        with self.assertRaisesRegex(SourceError, "HTML замість JSON"):
            probe_overpass(http, 48, 2)
        self.assertEqual(http.request_count, 1)
        self.assertEqual(http.overpass_attempts[0].status, 200)


class WikimediaTests(unittest.TestCase):
    def test_entities_localize_and_prefer_correct_claim_rank(self):
        http = Mock()
        http.json.return_value = {"entities": {"Q1": {
            "labels": {"uk": {"value": "Вежа"}, "en": {"value": "Tower"}},
            "descriptions": {"en": {"value": "Historic tower"}},
            "sitelinks": {"enwiki": {"title": "Tower of Test"}},
            "claims": {"P18": [entity_claim("Photo.jpg")],
                       "P856": [entity_claim("https://normal.example.com"),
                                entity_claim("https://official.example.com", "preferred")]},
        }, "Q2": {"missing": ""}}}
        result = fetch_entities(http, ["Q1", "Q2", "Q1", "invalid"])
        self.assertEqual(http.json.call_args.kwargs["params"]["ids"], "Q1|Q2")
        self.assertEqual(result["Q1"], {
            "name": "Вежа", "name_uk": "Вежа", "description": "Historic tower",
            "description_language": "en", "files": ("Photo.jpg",),
            "website_url": "https://official.example.com",
            "wikipedia": "https://en.wikipedia.org/wiki/Tower_of_Test",
        })
        self.assertNotIn("Q2", result)

    def test_commons_resolves_alias_and_requires_attribution(self):
        http = Mock()
        http.json.return_value = {"query": {"pages": [image_page()],
                                           "redirects": [{"from": "File:Alias.jpg", "to": "File:Photo.jpg"}]}}
        image = fetch_images(http, ["Alias.jpg"])["Alias.jpg"]
        self.assertEqual(image["image_license"], "CC BY-SA 4.0")
        self.assertIn("Test & Author", image["image_attribution"])
        for key in ("Artist", "LicenseUrl"):
            page = image_page()
            del page["imageinfo"][0]["extmetadata"][key]
            self.assertIsNone(parse_image(page))
        page = image_page()
        page["imageinfo"][0]["thumburl"] = "https://untrusted.example.com/file"
        self.assertIsNone(parse_image(page))

    def test_commons_accepts_official_thumbnail_and_cc_deed_url(self):
        http = Mock()
        page = image_page()
        page["title"] = "File:Étage Sud.jpg"
        info = page["imageinfo"][0]
        info["thumburl"] = "https://thumb.wikimedia.org/wikipedia/commons/photo.jpg"
        info["extmetadata"] = {
            "Attribution": {"value": {"en": "<a>Attributed Author</a>"}},
            "Artist": "<i>Another Name</i>",
            "LicenseShortName": "CC0",
            "LicenseUrl": {"value": "http://creativecommons.org/publicdomain/zero/1.0/deed.en"},
            "Restrictions": {"value": ""},
        }
        http.json.return_value = {"query": {"pages": [page]}}
        diagnostics = ImageDiagnostics()
        photos = fetch_images(http, ["E\u0301tage_Sud.jpg", "Missing.jpg"], diagnostics)
        self.assertEqual(diagnostics.received, {"Étage Sud.jpg"})
        self.assertEqual(diagnostics.accepted, {"Étage Sud.jpg"})
        self.assertEqual(set(diagnostics.rejected), {"Missing.jpg"})
        self.assertEqual(http.json.call_args.kwargs["data"]["iiurlwidth"], 640)
        photo = photos["Étage Sud.jpg"]
        self.assertEqual(photo["image_url"], info["thumburl"])
        self.assertIn("Attributed Author", photo["image_attribution"])
        self.assertTrue(photo["image_attribution"].endswith("https://creativecommons.org/publicdomain/zero/1.0/"))
        info["extmetadata"]["Restrictions"] = {"value": "Some restriction"}
        self.assertIsNone(parse_image(page))
        info["extmetadata"]["Restrictions"] = ""
        info["extmetadata"]["LicenseUrl"] = "https://creativecommons.org/publicdomain/zero/1.0/unknown"
        self.assertIsNone(parse_image(page))

    def test_months_across_year_and_leap_day(self):
        self.assertEqual(previous_months(NOW.date()),
                         ([date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)], date(2026, 12, 31)))
        self.assertEqual(previous_months(date(2028, 3, 18))[1], date(2028, 2, 29))

    def test_pageviews_encodes_title_and_requires_complete_period(self):
        http = Mock()
        items = [{"timestamp": f"2026{month}0100", "views": 5} for month in ("10", "11", "12")]
        http.json.return_value = {"items": items}
        self.assertEqual(fetch_views(http, "Café/Art?", NOW.date()), 15)
        self.assertIn("Caf%C3%A9%2FArt%3F/monthly/2026100100/2026123100", http.json.call_args.args[1])
        items.pop()
        self.assertIsNone(fetch_views(http, "Test", NOW.date()))
        http.json.return_value = {"items": items + [{"timestamp": "2026120100", "views": True}]}
        self.assertIsNone(fetch_views(http, "Test", NOW.date()))
        http.json.return_value = None
        self.assertIsNone(fetch_views(http, "Test", NOW.date()))


class PlaceServiceTests(unittest.TestCase):
    def test_complete_chain_keeps_source_fields_and_verified_enrichment(self):
        http = Mock(request_count=7, remaining_requests=48, request_counts={})
        http.json.side_effect = [
            *overpass_search(element(wikidata="Q1", fee="no")),
            {"entities": {"Q1": {
                "labels": {"uk": {"value": "Вежа"}},
                "descriptions": {"uk": {"value": "Історична вежа"}},
                "sitelinks": {"enwiki": {"title": "Test tower"}},
                "claims": {"P18": [entity_claim("Photo.jpg")]},
            }}},
            {"items": [{"timestamp": f"2026{month}0100", "views": 7}
                       for month in ("10", "11", "12")]},
            {"query": {"pages": [image_page()]}},
        ]
        report = collect_places(http, 48, 2, now=NOW, source="overpass")
        self.assertEqual(report.errors, {})
        self.assertEqual(report.requests, 7)
        self.assertEqual(len(report.places), 1)
        record = report.places[0]
        self.assertEqual((record.name, record.description, record.fee), ("Вежа", "Історична вежа", "no"))
        self.assertEqual(record.image_license, "CC BY-SA 4.0")
        self.assertEqual(record.popularity_views, 21)
        self.assertEqual(record.popularity_updated_at, NOW)
        self.assertEqual(record.description_language, "uk")
        self.assertEqual(report.counts["complete_views"], 1)

    def test_pageviews_prioritize_photo_and_use_another_p18_after_rejection(self):
        http = Mock(request_count=9, remaining_requests=48, request_counts={"Wikimedia Commons": 2})
        rejected = image_page()
        rejected["title"] = "File:Unlicensed.jpg"
        rejected["imageinfo"][0]["extmetadata"]["LicenseShortName"] = "Public domain"
        del rejected["imageinfo"][0]["extmetadata"]["LicenseUrl"]
        http.json.side_effect = [
            *overpass_search(element(wikidata="Q1"), element(number=43, wikidata="Q2")),
            {"entities": {
                "Q1": {"sitelinks": {"enwiki": {"title": "Quiet"}},
                       "claims": {"P18": [entity_claim("Quiet.jpg")]}},
                "Q2": {"sitelinks": {"enwiki": {"title": "Popular"}},
                       "claims": {"P18": [entity_claim("Unlicensed.jpg", "preferred"),
                                          entity_claim("Unused.jpg", "deprecated"),
                                          entity_claim("Photo.jpg")]}},
            }},
            {"items": [{"timestamp": f"2026{month}0100", "views": 7}
                       for month in ("10", "11", "12")]},
            {"items": [{"timestamp": f"2026{month}0100", "views": 7000}
                       for month in ("10", "11", "12")]},
            {"query": {"pages": [rejected, image_page() | {"title": "File:Quiet.jpg"}]}},
            {"query": {"pages": [image_page()]}},
        ]
        report = collect_places(http, 48, 2, now=NOW, source="overpass")
        self.assertEqual(report.errors, {})
        self.assertEqual(report.places[0].wikidata_id, "Q2")
        self.assertEqual(report.places[0].image_license, "CC BY-SA 4.0")
        self.assertEqual(http.json.call_args_list[-2].kwargs["data"]["titles"], "File:Unlicensed.jpg|File:Quiet.jpg")
        self.assertEqual(http.json.call_args_list[-1].kwargs["data"]["titles"], "File:Photo.jpg")
        self.assertEqual(set(report.images.rejected), {"Unlicensed.jpg"})
        self.assertEqual(report.requests_by_service, {"Wikimedia Commons": 2})

    def test_combined_ranking_can_prefer_unmeasured_interest(self):
        unmeasured = place(number=1, categories={4}, relevance=3, description="Known park")
        measured = place(number=2, categories={5}, popularity_views=80000)
        self.assertLess(route_rank(unmeasured, {4}), route_rank(measured, {4}))
        self.assertIsNone(unmeasured.popularity_views)

    def test_pageviews_leaves_request_budget_for_commons(self):
        session = Mock()
        session.request.side_effect = [
            *[reply(body=body) for body in overpass_search(element(wikidata="Q1"))],
            reply(body={"entities": {"Q1": {
                "sitelinks": {"enwiki": {"title": "Test"}},
                "claims": {"P18": [entity_claim("Photo.jpg")]},
            }}}),
            reply(body={"query": {"pages": [image_page()]}}),
        ]
        http = TourismHTTP("test@example.com", session=session, pause=Mock())
        http.request_count = REQUEST_LIMIT - 7
        report = collect_places(http, 48, 2, now=NOW, source="overpass")
        self.assertEqual(report.requests_by_service, {"Overpass": 4, "Wikidata": 1, "Wikimedia Commons": 1})
        self.assertEqual(report.pageviews_status["node:42"], "поза бюджетом HTTP")
        self.assertEqual(report.places[0].image_license, "CC BY-SA 4.0")

    def test_fresh_cache_avoids_network_and_outage_keeps_cache(self):
        cached = [place(categories={1}, updated_at=NOW,
                        wikipedia="https://en.wikipedia.org/wiki/Test",
                        popularity_views=12, popularity_updated_at=NOW)]
        http = Mock(request_count=0, remaining_requests=48, request_counts={})
        report = collect_places(http, 48, 2, cached, now=NOW, source="overpass")
        http.json.assert_not_called()
        self.assertTrue(report.cached)
        http.json.side_effect = SourceError("HTTP 503.")
        report = collect_places(http, 48, 2, cached, now=NOW, refresh=True, source="overpass")
        self.assertTrue(report.cached)
        self.assertIn("HTTP 503.", report.errors["Overpass"])
        self.assertEqual(report.places[0].popularity_views, 12)
        self.assertEqual(report.places[0].updated_at, NOW)

    def test_partial_enrichment_preserves_known_fields(self):
        earlier = NOW - timedelta(days=10)
        cached = [place(number=42, categories={1}, description="Cached description",
                        wikidata_id="Q1", updated_at=earlier)]
        http = Mock(request_count=2, remaining_requests=48, request_counts={})
        http.json.side_effect = [
            *overpass_search(element(wikidata="Q1")), SourceError("HTTP 429."),
        ]
        report = collect_places(http, 48, 2, cached, now=NOW, source="overpass")
        self.assertEqual(report.errors, {"Wikidata": "HTTP 429."})
        self.assertEqual(report.places[0].description, "Cached description")
        self.assertEqual(report.places[0].updated_at, NOW)
        self.assertEqual(cached[0].updated_at, earlier)

    def test_nearby_matching_qid_merges_but_other_osm_types_and_names_do_not(self):
        http = Mock(request_count=2, remaining_requests=48, request_counts={})
        http.json.side_effect = [
            *overpass_search(element(wikidata="Q1"), element("way", wikidata="Q1"),
                             element("relation"), element(number=44, wikidata="Q1") | {"lat": 48.95}),
            {"entities": {}},
        ]
        report = collect_places(http, 48, 2, now=NOW, source="overpass")
        self.assertEqual(len(report.places), 3)
        self.assertEqual(report.counts["duplicates"], 1)

    def test_unavailable_servers_or_interrupted_group_use_only_cache(self):
        old = NOW - timedelta(days=10)
        cached = [place(categories={1}, updated_at=old)]
        session = Mock()
        session.request.side_effect = [reply(502), reply(502), reply(503), reply(504)]
        http = TourismHTTP("test@example.com", session=session, pause=Mock())
        report = collect_places(http, 48, 2, cached, now=NOW, source="overpass")
        self.assertTrue(report.cached)
        self.assertIn("HTTP 504", report.errors["Overpass"])
        self.assertEqual([item.updated_at for item in report.places], [old])
        self.assertEqual(session.request.call_count, 4)
        session.request.side_effect = [reply(body=overpass_group(element())), reply(body={"elements": []})]
        report = collect_places(http, 48, 2, now=NOW, source="overpass")
        self.assertEqual(report.places, [])
        self.assertFalse(report.cached)
        self.assertIn("неповну вибірку", report.errors["Overpass"])
        self.assertNotIn("received", report.counts)

    def test_complete_empty_overpass_is_distinct_from_outage(self):
        http = Mock(request_count=4, remaining_requests=48, request_counts={})
        http.json.side_effect = overpass_search()
        report = collect_places(http, 48, 2, [place(updated_at=NOW)], refresh=True, now=NOW, source="overpass")
        self.assertEqual(report.places, [])
        self.assertEqual(report.counts["received"], 0)
        self.assertEqual(report.errors, {})
        self.assertFalse(report.cached)

    def test_pageviews_is_capped_per_operation(self):
        cached = [place(number=number, categories={1}, updated_at=NOW,
                        wikipedia=f"https://en.wikipedia.org/wiki/Test_{number}")
                  for number in range(35)]
        http = Mock(request_count=12, remaining_requests=48, request_counts={})
        http.json.return_value = None
        report = collect_places(http, 48, 2, cached, now=NOW, source="overpass", candidate_limit=12)
        self.assertEqual(http.json.call_count, 12)
        self.assertEqual(report.counts["unavailable_views"], 12)
        self.assertTrue(all(place.popularity_views is None for place in report.places))
        http.json.reset_mock()
        report = collect_places(http, 48, 2, cached, now=NOW, source="overpass")
        self.assertEqual(http.json.call_count, 30)
        self.assertEqual(list(report.pageviews_status.values()).count("поза лімітом кандидатів"), 5)


class ImportReportTests(unittest.TestCase):
    def test_report_shows_ranked_candidates_and_explicit_inspection(self):
        places = [place(number=number, categories={1}, wikidata_id=f"Q{number}")
                  for number in range(1, 22)]
        places[0].description = "Перевірений опис"
        places[0].description_language = "uk"
        places[20].name = "Поза першими двадцятьма"
        report = ImportReport(places=places, requests_by_service={"Wikidata": 2})
        report.pageviews_status[places[20].external_id] = "поза лімітом кандидатів"
        report.images.rejected["Unverified.jpg"] = "автора не встановлено"
        output = StringIO()
        with redirect_stdout(output):
            print_report(report, "geoapify", "Q21")
        top, inspected = output.getvalue().split("Перевірка Wikidata Q21:")
        self.assertIn("Wikidata: 2 HTTP-запитів", top)
        self.assertIn("Описів українською: 1", top)
        self.assertIn("Відхилено 1: автора не встановлено", top)
        self.assertIn("Перевірений опис", top)
        self.assertNotIn("Поза першими двадцятьма", top)
        self.assertIn("Поза першими двадцятьма", inspected)
        self.assertIn("Pageviews: немає даних · поза лімітом кандидатів", inspected)


class TransportTests(unittest.TestCase):
    def test_retries_once_and_respects_retry_after(self):
        session = Mock()
        limited = Mock(status_code=429, headers={"Retry-After": "3"})
        success = Mock(status_code=200, headers={})
        success.json.return_value = {"ok": 1}
        session.request.side_effect = [limited, success]
        pause = Mock()
        http = TourismHTTP("test@example.com", session=session, pause=pause)
        self.assertEqual(http.json("GET", "https://example.com"), {"ok": 1})
        pause.assert_called_once_with(3)
        self.assertIn("Priamui/1.0", session.request.call_args.kwargs["headers"]["User-Agent"])
        self.assertEqual(http.request_count, 2)
        session.request.side_effect = None
        session.request.return_value = Mock(status_code=503, headers={"Retry-After": "50"})
        with self.assertRaises(SourceError):
            http.json("GET", "https://example.com")
        self.assertEqual(http.request_count, 3)

    def test_timeouts_and_malformed_json(self):
        session = Mock()
        session.request.side_effect = requests.Timeout()
        http = TourismHTTP("test@example.com", session=session, pause=Mock())
        with self.assertRaises(SourceError):
            http.json("GET", "https://example.com")
        self.assertEqual(http.request_count, 2)
        session.request.side_effect = None
        session.request.return_value = Mock(status_code=200, json=Mock(side_effect=ValueError))
        with self.assertRaises(SourceError):
            http.json("GET", "https://example.com")


DSN = os.environ.get("PRIAMUI_PLACES_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тестова PostgreSQL для місць.")
class PlaceRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "")
        if not database.startswith("priamui_test_"):
            raise ValueError("Потрібна тестова БД priamui_test_*.")
        root = Path(__file__).resolve().parents[1] / "database"
        cls.repository = PlaceRepository(lambda: psycopg.connect(DSN))
        with psycopg.connect(DSN) as connection:
            if connection.execute("SELECT to_regclass('public.places')").fetchone()[0]:
                raise ValueError("Потрібна порожня тимчасова БД.")
            for filename in ("schema.sql", "seed.sql"):
                connection.execute((root / filename).read_text(encoding="utf-8"))
            country_id = connection.execute(
                "INSERT INTO countries (name, code) VALUES (%s, %s) RETURNING id", ("Test", "FR")
            ).fetchone()[0]
            cls.city_id = connection.execute(
                "INSERT INTO cities (name, country_id, latitude, longitude) VALUES (%s, %s, %s, %s) RETURNING id",
                ("Test", country_id, 48.85, 2.35),
            ).fetchone()[0]

    def test_trip_city_uses_saved_coordinates(self):
        with psycopg.connect(DSN) as connection:
            user_id = connection.execute("""
                INSERT INTO users (name, email, password_hash) VALUES (%s, %s, %s) RETURNING id
            """, ("Test", "places@example.com", "test-hash")).fetchone()[0]
            trip_id = connection.execute("""
                INSERT INTO trips (user_id, city_id, start_date, end_date, budget, currency)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """, (user_id, self.city_id, NOW.date(), NOW.date(), 100, "EUR")).fetchone()[0]
            connection.execute("INSERT INTO trip_interests (trip_id, category_id) VALUES (%s, %s)", (trip_id, 4))
        city = self.repository.trip_city(trip_id)
        self.assertEqual((city["id"], city["latitude"], city["longitude"], city["country_code"]),
                         (self.city_id, 48.85, 2.35, "FR"))
        self.assertEqual(city["interests"], [4])
        self.assertIsNone(self.repository.trip_city(trip_id + 1))

    def test_geoapify_and_overpass_share_osm_identity_and_store_opaque_id(self):
        shared = place(number=202, categories={1}, updated_at=NOW)
        geo_osm = place(number=202, categories={3}, discovery_source="geoapify")
        geo_opaque = Place("geo:" + "a" * 64, None, "Test park", 48.85, 2.35, {4},
                           discovery_source="geoapify")
        self.repository.save(self.city_id, [shared])
        self.repository.save(self.city_id, [geo_osm, geo_opaque])
        self.repository.save(self.city_id, [geo_osm, geo_opaque])
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT source, external_id, osm_type FROM places
                WHERE city_id = %s AND external_id IN (%s, %s) ORDER BY source
            """, (self.city_id, shared.external_id, geo_opaque.external_id)).fetchall()
        self.assertEqual(rows, [("geoapify", geo_opaque.external_id, None), ("osm", "node:202", "node")])
        records = {item.external_id: item for item in self.repository.load(self.city_id)}
        self.assertEqual(records["node:202"].categories, {1, 3})

    def test_upsert_keeps_ids_categories_and_existing_enrichment(self):
        first = place(number=10, categories={1, 2}, description="Old description", wikidata_id="Q1",
                      popularity_views=30, popularity_updated_at=NOW, updated_at=NOW)
        second = place(number=10, kind="way", categories={3})
        self.repository.save(self.city_id, [first, second])
        self.repository.save(self.city_id, [place(number=10, categories={2}),
                                           place(number=14, kind="relation", categories={9}, wikidata_id="Q1")])
        actual = {item.external_id: item for item in self.repository.load(self.city_id)}
        self.assertEqual(actual["node:10"].categories, {1, 2, 9})
        self.assertEqual(actual["way:10"].categories, {3})
        self.assertEqual(actual["node:10"].description, "Old description")
        self.assertEqual(actual["node:10"].popularity_views, 30)
        self.assertNotIn("relation:14", actual)

    def wikidata_place(self, identifier, city_id, **options):
        item = Candidate(identifier, 48.86, 2.36, 70, {"landmark"}, "landmarks", options.pop("nearby", False),
                         name_en="Seine Tower", countries={"fr"}, heritage=True)
        place = candidate_place(item, NOW)
        place.city_id = city_id
        for key, value in options.items():
            setattr(place, key, value)
        return place

    def test_wikidata_place_is_stored_once_and_reimport_keeps_id_and_metadata(self):
        self.repository.save(self.city_id, [self.wikidata_place("Q7701", self.city_id)], now=NOW)
        with psycopg.connect(DSN) as connection:
            first = connection.execute("SELECT id FROM places WHERE external_id='wd:Q7701'").fetchall()
        self.repository.save(self.city_id, [self.wikidata_place("Q7701", self.city_id)], now=NOW)
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT id, source, wikidata_id, tourist_type, tourism_metadata->>'sitelinks'
                FROM places WHERE external_id='wd:Q7701'
            """).fetchall()
        self.assertEqual(rows, [(first[0][0], "wikidata", "Q7701", "landmark", "70")])
        loaded = {item.external_id: item for item in self.repository.load(self.city_id)}
        self.assertEqual(loaded["wd:Q7701"].discovery_source, "wikidata")

    def test_wikidata_candidate_merges_into_existing_geoapify_row_by_qid(self):
        existing = place(number=7702, categories={1}, wikidata_id="Q7702", discovery_source="geoapify")
        self.repository.save(self.city_id, [existing], now=NOW)
        cached = self.repository.load(self.city_id)
        merged = merge_discovery([self.wikidata_place("Q7702", self.city_id)], cached, NOW, Counter())
        self.repository.save(self.city_id, merged, now=NOW)
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT external_id, source, tourism_metadata->>'sitelinks'
                FROM places WHERE wikidata_id='Q7702'
            """).fetchall()
        self.assertEqual(rows, [("node:7702", "osm", "70")])

    def test_wikidata_place_in_neighbouring_city_is_linked_through_nearby_places(self):
        with psycopg.connect(DSN) as connection:
            country_id = connection.execute("SELECT country_id FROM cities WHERE id=%s",
                                            (self.city_id,)).fetchone()[0]
            neighbour = connection.execute("""
                INSERT INTO cities (name, country_id, latitude, longitude) VALUES ('Neighbour', %s, 49.1, 2.4)
                RETURNING id
            """, (country_id,)).fetchone()[0]
        item = self.wikidata_place("Q7703", neighbour, distance_m=25_000, nearby=True)
        self.repository.save(self.city_id, [item], now=NOW)
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT p.city_id, n.destination_id, n.distance_m FROM places p
                JOIN nearby_places n ON n.place_id = p.id WHERE p.external_id = 'wd:Q7703'
            """).fetchall()
        self.assertEqual(rows, [(neighbour, self.city_id, 25_000)])
        self.assertIn("wd:Q7703", {item.external_id for item in self.repository.load(self.city_id)})

    def test_transaction_rolls_back_when_category_insert_fails(self):
        places = [place(number=100, categories={1}), place(number=101, categories={999})]
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.repository.save(self.city_id, places)
        self.assertFalse({"node:100", "node:101"} &
                         {item.external_id for item in self.repository.load(self.city_id)})
