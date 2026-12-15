"""Орієнтовна вартість входу: пріоритет джерел, склад групи, валюти й позначки."""

from datetime import date
from decimal import Decimal
import unittest

from services.price_estimates import daily_costs, entry_cost, group_units, parse_fee


def trip(**changes):
    return {"adults": 2, "child_ages": [], "currency": "EUR", **changes}


def venue(kind_tags=None, **changes):
    return {"name": "Place", "estimated_price": None, "currency": None, "fee": None,
            "tourism_metadata": {"tags": kind_tags or {}}, **changes}


class EntryCostTests(unittest.TestCase):
    def test_reference_price_and_free_entry_win_over_estimates(self):
        known = entry_cost(venue(estimated_price=Decimal(9), currency="EUR", fee="no"), "museum", trip())
        self.assertEqual((known.value, known.currency, known.state), (Decimal(9), "EUR", "орієнтовно"))
        free = entry_cost(venue(fee="no"), "large_museum", trip())
        self.assertEqual((free.state, free.value), ("відомо", Decimal(0)))
        self.assertEqual(free.note, "Вхід: безкоштовно.")

    def test_type_estimate_is_labelled_and_scaled_to_the_group(self):
        cost = entry_cost(venue(), "large_museum", trip())
        self.assertEqual((cost.state, cost.value), ("орієнтовно", Decimal(34)))
        self.assertIn("оцінка за типом місця", cost.note)
        # Діти до 6 років безкоштовно, старші платять половину.
        self.assertEqual(group_units(trip(child_ages=[4, 9])), Decimal("2.5"))
        self.assertEqual(entry_cost(venue(), "large_museum", trip(child_ages=[4, 9])).value, Decimal("43"))

    def test_free_types_and_unknown_types(self):
        for kind in ("park", "street", "cathedral", "landmark", "building"):
            cost = entry_cost(venue(), kind, trip())
            self.assertEqual((cost.state, cost.value), ("орієнтовно", Decimal(0)), kind)
            self.assertIn("зазвичай безкоштовно", cost.note)
        unknown = entry_cost(venue(), "other", trip())
        self.assertEqual((unknown.state, unknown.value), ("невідомо", None))

    def test_declared_fee_amount_uses_upper_bound_and_converts_currency(self):
        self.assertEqual(parse_fee("10-25€"), (Decimal(25), "EUR"))
        self.assertEqual(parse_fee("12,5 USD"), (Decimal("12.5"), "USD"))
        self.assertIsNone(parse_fee("yes"))
        self.assertIsNone(parse_fee("10"))
        cost = entry_cost(venue(fee="10-25€"), "landmark", trip())
        self.assertEqual(cost.value, Decimal(50))
        self.assertIn("OpenStreetMap", cost.note)
        in_pln = entry_cost(venue(fee="10€"), "landmark", trip(currency="PLN"))
        self.assertEqual((in_pln.currency, in_pln.value), ("PLN", Decimal(86)))

    def test_paid_entry_without_amount_and_towers(self):
        paid = entry_cost(venue(fee="yes"), "landmark", trip())
        self.assertEqual(paid.value, Decimal(26))
        self.assertIn("платний вхід", paid.note)
        tower = entry_cost(venue({"building": "tower"}), "landmark", trip())
        self.assertEqual(tower.value, Decimal(30))

    def test_unsupported_currency_stays_unknown(self):
        cost = entry_cost(venue(), "museum", trip(currency="JPY"))
        self.assertEqual((cost.state, cost.value), ("невідомо", None))


class DailyCostTests(unittest.TestCase):
    def test_food_and_transport_scale_with_group_and_days(self):
        food, transport = daily_costs(trip(), 3)
        self.assertEqual((food.label, food.state, food.value), ("Харчування", "орієнтовно", Decimal(210)))
        self.assertEqual((transport.label, transport.value), ("Місцевий транспорт", Decimal(48)))
        self.assertIn("Орієнтовно за 3 дн.", food.note)
        # Діти: харчування за половину, транспорт лише для дітей від 6 років.
        food, transport = daily_costs(trip(child_ages=[4, 9]), 1)
        self.assertEqual((food.value, transport.value), (Decimal(105), Decimal(20)))

    def test_other_currency_and_unsupported_currency(self):
        food, _ = daily_costs(trip(currency="PLN"), 1)
        self.assertEqual((food.currency, food.value), ("PLN", Decimal(301)))
        for costs in (daily_costs(trip(currency="JPY"), 2), daily_costs(trip(), 0)):
            self.assertEqual([(c.state, c.value) for c in costs], [("невідомо", None)] * 2)


if __name__ == "__main__":
    unittest.main()
