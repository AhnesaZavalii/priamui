"""Якість розкладу: години роботи за датою, тривалість, виїзди, географія та дублі. Лише синтетичні дані."""

from datetime import date, time, timedelta
import unittest

from services.itinerary_schedule import holiday_unconfirmed, hours_for_day, make_candidates
from services.itinerary_service import generate
from services.place_quality import assess
from tests.test_itinerary import snapshot
from tests.test_place_quality import attraction, plan_for


MONDAY = date(2026, 12, 21)
CHRISTMAS = date(2026, 12, 25)


def landmark(number, name, longitude=2.35, latitude=48.85, **changes):
    return attraction(number, name, 1, 300000, longitude=longitude, latitude=latitude, **changes)


def palace(number, name="Hill Palace", **changes):
    return attraction(number, name, 1, 400000, wikidata_id=f"Q{number}",
                      tourism_metadata={"languages": 40, "heritage": True, "tags": {"historic": "castle"}}, **changes)


class OpeningHoursTests(unittest.TestCase):
    def test_weekday_lists_with_public_holiday_token(self):
        hours = "Tu-Su,PH 09:00-18:00"
        self.assertEqual(hours_for_day(hours, 0, MONDAY), ([], True))
        self.assertEqual(hours_for_day(hours, 1, MONDAY + timedelta(days=1)), ([(540, 1080)], True))

    def test_fixed_holiday_and_date_rules(self):
        self.assertEqual(hours_for_day("Mo-Su 09:00-18:00; Dec 25 off", 4, CHRISTMAS), ([], True))
        self.assertEqual(hours_for_day("Mo-Su 09:00-18:00; Dec 25 off", 3, date(2026, 12, 24)), ([(540, 1080)], True))
        self.assertEqual(hours_for_day("Mo-Fr 09:00-17:00; PH off", 4, CHRISTMAS), ([], True))
        self.assertEqual(hours_for_day("Mo-Fr 09:00-17:00; PH off", 4, date(2026, 12, 18)), ([(540, 1020)], True))

    def test_months_follow_the_date_and_need_it(self):
        summer = "Apr-Sep: Mo-Su 10:00-20:00"
        self.assertEqual(hours_for_day(summer, 0, date(2026, 7, 6)), ([(600, 1200)], True))
        self.assertEqual(hours_for_day(summer, 0, MONDAY), ([], True))
        # Без дати сезон перевірити неможливо: години лишаються непідтвердженими.
        self.assertEqual(hours_for_day(summer, 0), ([(0, 1440)], False))

    def test_later_rule_overrides_and_overnight_hours_carry_over(self):
        self.assertEqual(hours_for_day("Mo-Su 10:00-18:00; Sa 10:00-14:00", 5), ([(600, 840)], True))
        self.assertEqual(hours_for_day("Fr-Sa 22:00-02:00", 5), ([(0, 120), (1320, 1440)], True))

    def test_holiday_policy_only_for_confirmed_rules(self):
        self.assertTrue(holiday_unconfirmed("Mo-Su 10:00-18:00", CHRISTMAS))
        self.assertFalse(holiday_unconfirmed("Mo-Su,PH 10:00-18:00", CHRISTMAS))
        self.assertFalse(holiday_unconfirmed("Mo-Su 10:00-18:00", MONDAY))


    def test_date_ranges_wrap_the_year_and_exceptions_beat_later_weekday_rules(self):
        hours = "Apr 02-Jan 31: Mo-Su 10:00-22:30; Feb 01-Apr 01: Mo-Su 10:00-18:00; Jan 01,Dec 25 off"
        self.assertEqual(hours_for_day(hours, 3, date(2027, 1, 14)), ([(600, 1350)], True))
        self.assertEqual(hours_for_day(hours, 2, date(2027, 2, 10)), ([(600, 1080)], True))
        self.assertEqual(hours_for_day(hours, 4, CHRISTMAS), ([], True))
        # Виняток для дати, записаний перед загальним правилом, не втрачається.
        self.assertEqual(hours_for_day("Jan 01,Dec 25 off; Tu-Su 09:00-18:00", 4, CHRISTMAS), ([], True))
        self.assertEqual(hours_for_day("Mo-Su 09:00-18:00;", 0, MONDAY), ([(540, 1080)], True))
        self.assertEqual(hours_for_day("09:30-23:45; Jun 21-Sep 02: 09:00-00:45; Jul 14 off", 3, date(2026, 7, 16)),
                         ([(0, 45), (540, 1440)], True))


class ClosedDaysTests(unittest.TestCase):
    def test_closed_weekday_is_never_planned(self):
        item = palace(1, opening_hours="Tu-Su,PH 09:00-18:00")
        result = plan_for(item, days=3)
        self.assertTrue(result.visits)
        self.assertTrue(all(visit.date.weekday() != 0 for visit in result.visits))

    def test_christmas_is_avoided_when_other_days_exist(self):
        data = snapshot(start_date=date(2026, 12, 24), end_date=date(2026, 12, 26))
        for hours in ("Mo-Su 10:00-18:00; PH off", "Mo-Su 10:00-18:00", "Mo-Su 10:00-18:00; Dec 25 off"):
            data["places"] = [attraction(3, "Large Museum", 3, 400000, opening_hours=hours)]
            visits = generate(data).visits
            self.assertTrue(visits, hours)
            self.assertNotIn(CHRISTMAS, [visit.date for visit in visits], hours)

    def test_museum_without_hours_avoids_christmas_but_worship_places_do_not(self):
        data = snapshot(start_date=date(2026, 12, 24), end_date=date(2026, 12, 26))
        data["places"] = [attraction(3, "Large Museum", 3, 400000)]
        self.assertNotIn(CHRISTMAS, [visit.date for visit in generate(data).visits])
        single = snapshot(start_date=CHRISTMAS, end_date=CHRISTMAS)
        single["places"] = [attraction(4, "Saint Aurelia Cathedral", 2, 400000)]
        visits = generate(single).visits
        self.assertTrue(visits)
        self.assertNotIn("У святковий день роботу закладу не підтверджено.", visits[0].notes)

    def test_single_christmas_day_respects_explicit_closure_and_flags_unconfirmed(self):
        def plan(hours):
            data = snapshot(start_date=CHRISTMAS, end_date=CHRISTMAS)
            data["places"] = [attraction(3, "Large Museum", 3, 400000, opening_hours=hours)]
            return generate(data)

        self.assertFalse(plan("Mo-Su 10:00-18:00; PH off").visits)
        unconfirmed = plan("Mo-Su 10:00-18:00")
        self.assertTrue(unconfirmed.visits)
        self.assertIn("У святковий день роботу закладу не підтверджено.", unconfirmed.visits[0].notes)


class DurationAndExcursionTests(unittest.TestCase):
    def test_major_palace_gets_more_time_than_a_regular_visit(self):
        candidates, _, _ = make_candidates(snapshot()["trip"], [palace(1)])
        candidate = candidates[1]
        self.assertEqual((candidate.kind, candidate.quality.tier), ("palace", 1))
        self.assertGreaterEqual(candidate.duration, 150)

    def test_excursion_has_round_trip_lunch_rest_and_realistic_return(self):
        remote = palace(5, city_id=2, nearby_for=1, latitude=49.15, longitude=2.35)
        result = plan_for(remote, days=1)
        visit = result.visits[0]
        self.assertGreaterEqual(visit.duration, 180)
        text = " ".join(visit.notes)
        self.assertIn("Зворотна дорога", text)
        self.assertIn("на відпочинок", text)
        self.assertIn("Повернення до міста орієнтовно", text)
        start = visit.start.hour * 60 + visit.start.minute
        back = start + visit.duration + int(text.split("Зворотна дорога орієнтовно ")[1].split(" ")[0])
        self.assertLessEqual(back, time(21).hour * 60)
        self.assertEqual(len([v for v in result.visits if v.day == 1]), 1)


    def test_long_visit_before_lunch_is_not_pushed_to_the_afternoon(self):
        short = landmark(1, "Alder Tower")
        museum = attraction(3, "Large Museum", 3, 400000, opening_hours="Mo-Su 10:00-18:00")
        result = plan_for(short, museum, category_ids=[1, 3])
        visit = next(v for v in result.visits if v.place["id"] == 3)
        self.assertLess(visit.start, time(12, 30))
        self.assertIn("на обід", " ".join(visit.notes))

    def test_theme_park_gets_a_day_when_entertainment_is_chosen(self):
        from tests.test_place_quality import park
        sights = [landmark(i, f"Tower {i}", 2.30 + i / 50) for i in range(1, 7)]
        result = plan_for(*sights, park(), days=4, category_ids=[1, 6])
        self.assertIn("amusement", {visit.kind for visit in result.visits})


class GroupingTests(unittest.TestCase):
    def test_clusters_stay_on_their_own_days(self):
        west = [landmark(1, "Alder Tower", 2.30), landmark(3, "Birch Hall", 2.305), landmark(5, "Cedar Arch", 2.309)]
        east = [landmark(2, "Dune Tower", 2.40), landmark(4, "Elm Hall", 2.405), landmark(6, "Fir Arch", 2.409)]
        result = plan_for(*west, *east, days=2)
        day_of = {visit.place["id"]: visit.day for visit in result.visits}
        self.assertEqual({day_of[i] for i in (1, 3, 5)}, {day_of[1]})
        self.assertEqual({day_of[i] for i in (2, 4, 6)}, {day_of[2]})
        self.assertNotEqual(day_of[1], day_of[2])

    def test_secondary_place_joins_the_day_of_its_neighbour(self):
        first = landmark(1, "Alder Tower", 2.30)
        second = landmark(2, "Dune Tower", 2.40)
        garden = attraction(3, "Quiet Park", 4, 20000, longitude=2.401, wikidata_id="Q3",
                            tourism_metadata={"languages": 20})
        result = plan_for(first, second, garden, days=3, category_ids=[1, 4])
        day_of = {visit.place["id"]: visit.day for visit in result.visits}
        self.assertEqual(day_of[3], day_of[2])
        self.assertNotEqual(day_of[1], day_of[2])


class PopularityOrderTests(unittest.TestCase):
    def test_most_famous_district_goes_first_when_it_is_open(self):
        quiet = [attraction(i, f"Quiet {name}", 1, 150000, longitude=2.30 + i / 1000, wikidata_id=f"Q{i}",
                            tourism_metadata={"languages": 30}) for i, name in ((1, "Tower"), (3, "Hall"), (5, "Arch"))]
        famous = [attraction(i, f"Famous {name}", 1, 800000, longitude=2.40 + i / 1000, wikidata_id=f"Q{i}",
                             tourism_metadata={"languages": 150}) for i, name in ((2, "Tower"), (4, "Hall"), (6, "Arch"))]
        result = plan_for(*quiet, *famous, days=2)
        day_of = {visit.place["id"]: visit.day for visit in result.visits}
        self.assertEqual({day_of[i] for i in (2, 4, 6)}, {1})
        self.assertEqual({day_of[i] for i in (1, 3, 5)}, {2})

    def test_famous_place_closed_on_day_one_moves_to_first_open_day(self):
        closed_sunday = attraction(2, "Famous Tower", 1, 800000, longitude=2.40, wikidata_id="Q2",
                                   opening_hours="Mo-Sa 09:00-18:00", tourism_metadata={"languages": 150})
        quiet = attraction(1, "Quiet Tower", 1, 150000, longitude=2.30, wikidata_id="Q1",
                           tourism_metadata={"languages": 30})
        result = plan_for(quiet, closed_sunday, days=2)
        day_of = {visit.place["id"]: visit.day for visit in result.visits}
        self.assertEqual((day_of[1], day_of[2]), (1, 2))


class EveningAndRenownTests(unittest.TestCase):
    def test_tower_is_planned_last_and_in_the_evening(self):
        spire = attraction(9, "Observation Spire", 1, 900000, longitude=2.300, wikidata_id="Q9",
                           tourism_metadata={"languages": 120, "tags": {"building": "tower"}})
        others = [attraction(i, f"Old {name}", 1, 200000, longitude=2.30 + i / 1000, wikidata_id=f"Q{i}",
                             tourism_metadata={"languages": 40}) for i, name in ((1, "Hall"), (2, "Arch"))]
        result = plan_for(spire, *others, days=1)
        visits = result.visits
        self.assertEqual(visits[-1].place["id"], 9)
        self.assertGreaterEqual(visits[-1].start, time(17))
        self.assertGreater(len(visits), 1)

    def test_famous_place_of_a_holiday_day_is_swapped_into_the_first_day(self):
        trip = dict(start_date=date(2026, 12, 24), end_date=CHRISTMAS, category_ids=[1, 3])
        museum = attraction(2, "Grand Museum", 3, 500000, longitude=2.355, wikidata_id="Q2",
                            tourism_metadata={"languages": 80})
        side = attraction(3, "Side Arch", 1, 150000, longitude=2.356, wikidata_id="Q3",
                          tourism_metadata={"languages": 30})
        star = attraction(1, "Star Arch", 1, 900000, longitude=2.300, wikidata_id="Q1",
                          tourism_metadata={"languages": 150})
        twin = attraction(4, "Star Hall", 1, 200000, longitude=2.301, wikidata_id="Q4",
                          tourism_metadata={"languages": 40})
        data = snapshot(**trip)
        data["places"] = [museum, side, star, twin]
        visits = generate(data).visits
        day_of = {visit.place["id"]: visit.day for visit in visits}
        # Музей у святковий день без підтверджених годин лишається на 24 грудня, тому найвідоміше місце
        # міняється місцями з менш відомим сусідом і потрапляє в перший день.
        self.assertEqual(day_of[2], 1)
        self.assertEqual(day_of[1], 1)
        self.assertEqual(day_of[3], 2)

    def test_more_famous_places_win_the_limited_days(self):
        famous = [attraction(i, f"Famous {i}", 1, 900000, longitude=2.30 + i * 0.02, wikidata_id=f"Q{i}",
                             tourism_metadata={"languages": 150}) for i in (1, 2)]
        filler = [attraction(10 + i, f"Filler {i}", 1, 60000, longitude=2.30 + i * 0.02, wikidata_id=f"Q{10 + i}",
                             tourism_metadata={"languages": 20}) for i in range(8)]
        result = plan_for(*filler, *famous, days=1)
        self.assertTrue({1, 2} <= {visit.place["id"] for visit in result.visits})


class ExteriorNoteTests(unittest.TestCase):
    def test_exterior_advice_is_not_shown_for_paid_entry(self):
        def notes(**changes):
            item = attraction(1, "Old Hall", 1, 300000, wikidata_id="Q1", **changes,
                              tourism_metadata={"languages": 60, "heritage": True,
                                                "categories": ["tourism.sights.building"]})
            visit = plan_for(item).visits[0]
            self.assertEqual(visit.kind, "building")
            return " ".join(visit.notes)

        self.assertIn("оглянути ззовні", notes())
        self.assertNotIn("оглянути ззовні", notes(fee="yes"))


class SameSiteTests(unittest.TestCase):
    def kept(self, items, **options):
        trip = snapshot(**options)["trip"]
        return set(make_candidates(trip, items)[0])

    def test_component_of_one_complex_is_not_planned_twice(self):
        cathedral = attraction(1, "Aurelia Cathedral", 2, 300000, latitude=48.8500)
        museum = attraction(2, "Aurelia Treasury Museum", 3, 90000, latitude=48.8510)
        self.assertEqual(len(self.kept([cathedral, museum], category_ids=[2, 3]) & {1, 2}), 1)

    def test_interests_decide_which_record_is_kept(self):
        cathedral = attraction(1, "Aurelia Cathedral", 2, 300000, latitude=48.8500)
        museum = attraction(2, "Aurelia Treasury Museum", 3, 90000, latitude=48.8510)
        self.assertEqual(self.kept([cathedral, museum], category_ids=[3]) & {1, 2}, {2})

    def test_records_in_different_languages_merge_through_alternative_names(self):
        alias = lambda name: {"alt_names": [name]}
        palace_record = attraction(1, "Палац Альфа", 1, 300000, wikidata_id="Q10", latitude=48.8500,
                                   tourism_metadata={"wd_type": "palace", "heritage": True, "languages": 40, **alias("Alpha Palace")})
        museum_record = attraction(2, "Музей Альфа", 3, 200000, latitude=48.8505, wikidata_id="Q11",
                                   opening_hours="Tu-Su 10:00-18:00", tourism_metadata=alias("Alpha Museum"))
        part = attraction(3, "Alpha Gate", 1, 200000, latitude=48.8520, wikidata_id="Q12",
                          tourism_metadata={"wd_type": "landmark", "part_of": ["Q10"], "languages": 30})
        candidates, _, _ = make_candidates(snapshot(category_ids=[1, 3])["trip"], [palace_record, museum_record, part])
        self.assertIn(2, candidates)
        self.assertNotIn(1, candidates)
        self.assertIn("Q10", candidates[2].place["tourism_metadata"]["merged_ids"])
        # Частина комплексу, що посилається на видалений запис, не планується окремо після вибору музею.
        result = plan_for(palace_record, museum_record, part, category_ids=[1, 3])
        self.assertEqual(len([v for v in result.visits if v.place["id"] in {1, 2, 3}]), 1)

    def test_different_names_with_one_common_word_are_not_merged(self):
        palace_record = attraction(1, "Dune Ironworks Palace", 1, 300000, latitude=48.8500)
        museum_record = attraction(2, "Dune Textile Museum", 3, 300000, latitude=48.8505)
        self.assertEqual(self.kept([palace_record, museum_record], category_ids=[1, 3]) & {1, 2}, {1, 2})

    def test_neighbours_and_distant_namesakes_are_kept(self):
        near = attraction(1, "Aurelia Cathedral", 2, 300000, latitude=48.8500)
        other = attraction(2, "Bellona Garden Museum", 3, 90000, latitude=48.8510)
        far = attraction(3, "Aurelia Treasury Museum", 3, 90000, latitude=48.8600)
        self.assertEqual(self.kept([near, other, far], category_ids=[2, 3]) & {1, 2, 3}, {1, 2, 3})


if __name__ == "__main__":
    unittest.main()
