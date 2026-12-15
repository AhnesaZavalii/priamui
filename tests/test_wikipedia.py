"""Описи та головні зображення з Вікіпедії: лише підмінені відповіді, без мережі."""

from datetime import datetime, timezone
import unittest

from services.overpass_service import Place
from services.place_service import ImportReport, add_lead_image, enrich_wikipedia, needs_enrichment, summary_due
from services.tourism_http import SourceError
from services.wikipedia_service import article_url, fetch_pages, tidy_summary


NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
EN = "https://en.wikipedia.org/w/api.php"
UK = "https://uk.wikipedia.org/w/api.php"


class FakeHTTP:
    """Відповідає за мовою запиту; page-и задаються у вигляді готових словників MediaWiki."""

    def __init__(self, english=(), ukrainian=(), error=None, limit=72, normalized=()):
        self.english, self.ukrainian, self.error = list(english), list(ukrainian), error
        self.normalized = list(normalized)
        self.calls = []
        self.limit, self.request_count = limit, 0

    @property
    def remaining_requests(self):
        return self.limit - self.request_count

    def json(self, method, url, **kwargs):
        self.request_count += 1
        self.calls.append((url, kwargs["data"]))
        if self.error and url == UK:
            raise self.error
        pages = self.english if url == EN else self.ukrainian
        return {"query": {"pages": pages, "normalized": self.normalized}}


def article(title, extract="", image=None, uk=None):
    page = {"title": title, "extract": extract}
    if image:
        page["pageimage"] = image
    if uk:
        page["langlinks"] = [{"lang": "uk", "title": uk}]
    return page


def place(number=1, wikipedia="https://en.wikipedia.org/wiki/Eiffel_Tower", **meta):
    return Place(f"node/{number}", "node", f"Place {number}", 48.85, 2.29, {1}, wikipedia=wikipedia,
                 tourism_metadata=dict(meta))


def run(http, *places, limit=60):
    report = ImportReport(places=list(places), now=NOW)
    enrich_wikipedia(http, report.places, report, limit)
    return report


class SummaryTextTests(unittest.TestCase):
    def test_only_ukrainian_text_without_parentheses_and_cut_at_a_sentence(self):
        text = "Ейфелева вежа (фр. Tour Eiffel) — металева вежа в Парижі. " + "Вона має висоту понад 300 метрів. " * 12
        result = tidy_summary(text)
        self.assertTrue(result.startswith("Ейфелева вежа — металева вежа в Парижі."))
        self.assertNotIn("(", result)
        self.assertTrue(result.endswith("."))
        self.assertLessEqual(len(result), 320)
        self.assertIsNone(tidy_summary("The Eiffel Tower is a wrought-iron lattice tower in Paris."))
        self.assertIsNone(tidy_summary(""))
        self.assertIsNone(tidy_summary(None))

    def test_article_url_is_quoted(self):
        self.assertEqual(article_url("uk", "Ейфелева вежа"),
                         "https://uk.wikipedia.org/wiki/%D0%95%D0%B9%D1%84%D0%B5%D0%BB%D0%B5%D0%B2%D0%B0_%D0%B2%D0%B5%D0%B6%D0%B0")


class FetchPagesTests(unittest.TestCase):
    def test_parses_extract_image_and_ukrainian_link_and_follows_normalization(self):
        http = FakeHTTP([article("Eiffel Tower", "Intro.", "Tour_Eiffel_Wikimedia_Commons_(cropped).jpg", "Ейфелева вежа")],
                        normalized=[{"from": "eiffel_tower", "to": "Eiffel Tower"}])
        result = fetch_pages(http, "en", ["eiffel_tower"], links=True)
        self.assertEqual(result["eiffel_tower"]["uk_title"], "Ейфелева вежа")
        self.assertEqual(result["eiffel_tower"]["image"], "Tour Eiffel Wikimedia Commons (cropped).jpg")
        url, params = http.calls[0]
        self.assertEqual(url, EN)
        self.assertEqual(params["lllang"], "uk")
        self.assertIn("langlinks", params["prop"])

    def test_missing_articles_and_bad_shapes(self):
        http = FakeHTTP([{"title": "Nothing", "missing": True}, "not a page"])
        self.assertEqual(fetch_pages(http, "en", ["Nothing"]), {})
        with self.assertRaises(SourceError):
            fetch_pages(type("H", (), {"json": lambda *a, **k: {"query": {}}})(), "en", ["x"])
        with self.assertRaises(ValueError):
            fetch_pages(http, "en", [f"T{i}" for i in range(21)])


class EnrichmentTests(unittest.TestCase):
    def test_ukrainian_summary_and_lead_image_are_saved_and_stamped(self):
        item = place(files=["Old.jpg"])
        item.photo_checked_at = NOW
        http = FakeHTTP([article("Eiffel Tower", "Intro.", "Lead.jpg", "Ейфелева вежа")],
                        [article("Ейфелева вежа", "Ейфелева вежа — металева вежа в Парижі.", "Lead.jpg")])
        report = run(http, item)
        self.assertEqual(item.tourism_metadata["summary"]["text"], "Ейфелева вежа — металева вежа в Парижі.")
        self.assertIn("uk.wikipedia.org/wiki/", item.tourism_metadata["summary"]["url"])
        # Зображення зі статті — перший варіант, і Commons буде запитано знову в цьому ж запуску.
        self.assertEqual(item.tourism_metadata["files"], ["Lead.jpg", "Old.jpg"])
        self.assertIsNone(item.photo_checked_at)
        self.assertEqual(item.tourism_metadata["summary_checked_at"], NOW.isoformat())
        self.assertIn(item, report.changed())
        self.assertEqual(len(http.calls), 2)
        self.assertFalse(summary_due(item, NOW))

    def test_places_sharing_an_article_use_one_request_and_no_ukrainian_article_keeps_english_out(self):
        first, second = place(1), place(2)
        http = FakeHTTP([article("Eiffel Tower", "English only.", "Lead.jpg")])
        run(http, first, second)
        self.assertEqual(len(http.calls), 1)
        for item in (first, second):
            self.assertNotIn("summary", item.tourism_metadata)
            self.assertEqual(item.tourism_metadata["files"], ["Lead.jpg"])
            self.assertTrue(item.tourism_metadata["summary_checked_at"])

    def test_existing_photo_is_not_replaced(self):
        item = place()
        item.image_url, item.image_license, item.image_attribution = "https://x.invalid/a.jpg", "CC BY 4.0", "A"
        add_lead_image(item, "Lead.jpg")
        self.assertNotIn("files", item.tourism_metadata)

    def test_failure_keeps_partial_results_and_does_not_stamp(self):
        item = place()
        http = FakeHTTP([article("Eiffel Tower", "x", "Lead.jpg", "Ейфелева вежа")], error=SourceError("HTTP 503."))
        report = run(http, item)
        self.assertEqual(report.errors["Wikipedia"], "HTTP 503.")
        self.assertEqual(item.tourism_metadata["files"], ["Lead.jpg"])
        self.assertNotIn("summary_checked_at", item.tourism_metadata)
        self.assertTrue(summary_due(item, NOW))

    def test_budget_reserve_and_limit_stop_requests(self):
        http = FakeHTTP([], limit=10)
        report = run(http, place())
        self.assertFalse(http.calls)
        self.assertIn("Wikipedia", report.errors)
        http = FakeHTTP([article("Eiffel Tower", "x")])
        run(http, place(1), place(2, wikipedia="https://en.wikipedia.org/wiki/Louvre"), limit=1)
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(http.calls[0][1]["titles"], "Eiffel Tower")

    def test_due_after_month_and_without_article(self):
        item = place(summary_checked_at=NOW.isoformat())
        self.assertFalse(summary_due(item, NOW))
        self.assertTrue(summary_due(item, datetime(2027, 2, 1, tzinfo=timezone.utc)))
        self.assertFalse(summary_due(place(wikipedia=None), NOW))
        self.assertTrue(needs_enrichment(place(), NOW))


if __name__ == "__main__":
    unittest.main()
