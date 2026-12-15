from datetime import date, datetime, time
from decimal import Decimal
import unittest
from unittest.mock import patch

from services.city_cover import fetch_cover
from services.itinerary_edit import EditError, changed, layout_from_rows
from services.result_page import build_budget, build_day, local_time, plural
from services.tourism_http import SourceError


def visit(place_id, name, start, minutes, cost, **extra):
    return {"place_id": place_id, "name": name, "visit_time": time(*start), "duration_minutes": minutes,
            "estimated_cost": cost, "description": "Опис.", "description_url": None, "image_url": None,
            "latitude": 48.8, "longitude": 2.3, "website_url": None, "booking_url": None, "tourist_type": "museum",
            "category_names": [], "notes": "", "price": None, **extra}


META = {"1": {"transfer": 20, "origin": "centre", "lunch": 60, "rest": 15, "back": 0, "verified": True,
              "holiday": False, "state": "орієнтовно"},
        "2": {"transfer": 10, "origin": "previous", "lunch": 0, "rest": 0, "back": 40, "verified": False,
              "holiday": False, "state": "відомо"}}


class DayBlocksTests(unittest.TestCase):
    def setUp(self):
        visits = [visit(1, "Перше", (12, 30), 135, Decimal(20)), visit(2, "Друге", (15, 0), 60, Decimal(0))]
        self.day = build_day(1, date(2027, 3, 2), visits, META, {"1": {"lunch": ["12:30", "13:30"]}}, None, "EUR")

    def test_lunch_and_rest_are_not_part_of_visit_duration(self):
        first = self.day["cards"][0]
        self.assertEqual((first["start"], first["end"], first["duration"]), ("12:30", "13:30", "1 год"))

    def test_blocks_follow_the_day_in_order(self):
        kinds = [block["type"] for block in self.day["blocks"]]
        self.assertEqual(kinds, ["move", "visit", "lunch", "rest", "move", "visit", "return"])
        lunch = next(block for block in self.day["blocks"] if block["type"] == "lunch")
        self.assertEqual((lunch["start"], lunch["minutes"]), ("13:30", 60))

    def test_unverified_hours_are_flagged_and_prices_keep_their_state(self):
        first, second = self.day["cards"]
        self.assertEqual(first["price"]["state"], "estimate")
        self.assertTrue(first["price"]["text"].startswith("≈ "))
        self.assertEqual(second["price"]["state"], "free")
        self.assertEqual(second["price"]["text"], "Зазвичай безкоштовно" if META["2"]["state"] != "відомо" else "Безкоштовно")
        self.assertTrue(any("Години" in flag for flag in second["flags"]))

    def test_unknown_price_is_not_shown_as_free(self):
        day = build_day(1, date(2027, 3, 2), [visit(3, "Без ціни", (10, 0), 60, None)], {}, {}, None, "EUR")
        self.assertEqual(day["cards"][0]["price"]["state"], "unknown")
        self.assertIn("не підтверджено", day["cards"][0]["price"]["text"])

    def test_legacy_visit_without_saved_details_still_renders(self):
        day = build_day(1, date(2027, 3, 2), [visit(3, "Старий", (10, 0), 90, Decimal(5), notes="Примітка")], {}, {}, None, "EUR")
        self.assertEqual(day["cards"][0]["duration"], "1 год 30 хв")
        self.assertEqual([block["type"] for block in day["blocks"]], ["visit"])


class BudgetTests(unittest.TestCase):
    def costs(self):
        return [
            {"label": "Житло", "state": "орієнтовно", "value": "300", "currency": "EUR", "note": "", "group": "lodging"},
            {"label": "Музей", "state": "відомо", "value": "40", "currency": "EUR", "note": "Вхід: 40", "group": "tickets"},
            {"label": "Харчування", "state": "орієнтовно", "value": "100", "currency": "EUR", "note": "", "group": "food"},
            {"label": "Інші витрати", "state": "невідомо", "value": None, "currency": None, "note": "", "group": "other"},
        ]

    def test_totals_states_remaining_and_unknown(self):
        trip = {"budget": Decimal(1000), "currency": "EUR"}
        budget = build_budget(trip, {"currency": "EUR", "costs": self.costs(), "reserve": Decimal(60)}, {"Музей"})
        self.assertEqual(budget["known"], "40 EUR")
        self.assertEqual(budget["estimated"], "400 EUR")
        self.assertEqual(budget["left"], "500 EUR")
        self.assertFalse(budget["over"])
        self.assertTrue(budget["has_unknown"])
        self.assertEqual([row["text"] for row in budget["rows"]][-1], None)
        self.assertAlmostEqual(sum(s["percent"] for s in budget["segments"]), 100, delta=2)
        self.assertIn("reserve", {s["key"] for s in budget["segments"]})

    def test_overspending_is_reported_without_negative_segments(self):
        trip = {"budget": Decimal(300), "currency": "EUR"}
        budget = build_budget(trip, {"currency": "EUR", "costs": self.costs(), "reserve": Decimal(0)}, set())
        self.assertTrue(budget["over"])
        self.assertTrue(all(s["key"] != "left" for s in budget["segments"]))

    def test_old_results_without_groups_are_classified_by_label(self):
        costs = [{k: v for k, v in c.items() if k != "group"} for c in self.costs()]
        budget = build_budget({"budget": Decimal(1000), "currency": "EUR"},
                              {"currency": "EUR", "costs": costs, "reserve": 0}, {"Музей"})
        self.assertEqual({s["key"] for s in budget["segments"]} - {"left"}, {"lodging", "tickets", "food"})


class HelperTests(unittest.TestCase):
    def test_plural_and_time(self):
        self.assertEqual([plural(n, "день", "дні", "днів") for n in (1, 2, 5, 11, 22)],
                         ["1 день", "2 дні", "5 днів", "11 днів", "22 дні"])
        self.assertEqual(local_time("2027-01-10T23:00:00+01:00"), "10.01.2027 23:00")
        self.assertEqual(local_time(None), "")


class EditLayoutTests(unittest.TestCase):
    def test_layout_and_changes_do_not_mutate_the_original(self):
        rows = [{"place_id": 5, "day_number": 1, "visit_order": 1}, {"place_id": 6, "day_number": 1, "visit_order": 2},
                {"place_id": 7, "day_number": 2, "visit_order": 1}]
        layout = layout_from_rows(date(2027, 3, 2), rows)
        self.assertEqual(layout, {date(2027, 3, 2): [5, 6], date(2027, 3, 3): [7]})
        self.assertEqual(changed(layout, 6, 9)[date(2027, 3, 2)], [5, 9])
        self.assertEqual(changed(layout, 7)[date(2027, 3, 3)], [])
        self.assertEqual(layout[date(2027, 3, 2)], [5, 6])
        with self.assertRaises(EditError):
            changed(layout, 99)


class CoverTests(unittest.TestCase):
    class Http:
        def __init__(self, *answers):
            self.answers = list(answers)

        def json(self, method, url, **options):
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    city = {"name": "Париж", "international_name": "Paris", "latitude": 48.85, "longitude": 2.35}

    def article(self, lat, lon):
        return {"query": {"pages": [{"title": "Paris", "pageimage": "Paris.jpg",
                                     "coordinates": [{"lat": lat, "lon": lon}]}]}}

    def test_cover_uses_article_image_when_coordinates_match(self):
        commons = {"query": {"pages": [{"title": "File:Paris.jpg", "imageinfo": [{
            "thumburl": "https://upload.wikimedia.org/x.jpg", "url": "https://upload.wikimedia.org/x.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Paris.jpg", "mime": "image/jpeg",
            "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"},
                            "Artist": {"value": "Автор"}}}]}]}}
        cover = fetch_cover(self.Http(self.article(48.86, 2.34), commons), self.city)
        self.assertEqual(cover["image_license"], "CC BY-SA 4.0")

    def test_article_about_a_distant_namesake_is_rejected(self):
        self.assertIsNone(fetch_cover(self.Http(self.article(33.66, -95.55)), self.city))

    def test_source_failure_gives_no_cover_instead_of_an_error(self):
        self.assertIsNone(fetch_cover(self.Http(SourceError("HTTP 503.")), self.city))


if __name__ == "__main__":
    unittest.main()
