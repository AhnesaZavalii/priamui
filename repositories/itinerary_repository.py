"""Знімок вхідних даних і транзакційне збереження trip_places."""

from collections import defaultdict
from datetime import datetime, timedelta

from psycopg.rows import dict_row

from trip_models import DEFAULT_TRAVEL_PACE


HIDDEN_NOTES = ("Tier ", "Pageviews:", "Центр цього дня.", "Доповнення до маршруту цього дня.",
                "Орієнтовний час відвідування й переміщення.", "Коротка перерва перед відвідуванням")


def plan_details(plan):
    """Складові розкладу, які сторінка показує окремими блоками (дорога, обід, відпочинок, повернення)."""
    visits = {}
    for visit in plan.visits:
        visits[str(visit.place["id"])] = {
            "transfer": visit.transfer_minutes, "origin": visit.origin, "lunch": visit.lunch_minutes,
            "rest": visit.rest_minutes, "back": visit.return_minutes, "verified": visit.hours_verified,
            "holiday": visit.holiday_risk, "state": visit.cost.state, "price": visit.cost.note,
        }
    days = {}
    for summary in plan.days:
        lunch = summary.day.lunch
        days[str(summary.day.number)] = {
            "lunch": [lunch[0].strftime("%H:%M"), lunch[1].strftime("%H:%M")] if lunch else None,
            "meal": summary.meal_suggestion,
        }
    return {"visits": visits, "days": days}


def cost_rows(plan):
    return [{"label": cost.label, "state": cost.state, "currency": cost.currency, "note": cost.note,
             "group": cost.group, "value": str(cost.value) if cost.value is not None else None}
            for cost in plan.costs]


def evening_rows(plan):
    rows = []
    for summary in plan.days:
        slot = summary.evening
        if slot:
            rows.append({"day": summary.day.number, "place_id": slot.candidate.place["id"],
                         "start": slot.start.strftime("%H:%M"), "end": slot.end.strftime("%H:%M"),
                         "hours_verified": slot.hours_verified})
    return rows


class ItineraryRepository:
    def __init__(self, connect):
        self.connect = connect

    @staticmethod
    def snapshot(cursor, trip_id):
        trip = cursor.execute("""
            SELECT t.id, t.city_id, t.start_date, t.end_date, t.budget, t.currency,
                   c.name AS city, c.latitude, c.longitude, origin.name AS departure_city,
                   p.departure_city_id, COALESCE(p.need_accommodation, false) AS need_accommodation,
                   p.rooms_count, COALESCE(p.has_pets, false) AS has_pets,
                   COALESCE(p.travel_pace, %s) AS travel_pace,
                   ARRAY_REMOVE(ARRAY[CASE WHEN p.need_flight THEN 'flight' END,
                                      CASE WHEN p.need_bus THEN 'bus' END,
                                      CASE WHEN p.need_train THEN 'train' END], NULL) AS modes,
                   ARRAY(SELECT age FROM travelers WHERE trip_id=t.id AND traveler_type='child' ORDER BY id) AS child_ages,
                   (SELECT count(*) FROM travelers WHERE trip_id=t.id AND traveler_type='adult') AS adults,
                   ARRAY(SELECT category_id FROM trip_interests WHERE trip_id=t.id ORDER BY category_id) AS category_ids,
                   ARRAY(SELECT cat.name FROM trip_interests i JOIN categories cat ON cat.id=i.category_id
                         WHERE i.trip_id=t.id ORDER BY i.category_id) AS category_names
            FROM trips t JOIN cities c ON c.id=t.city_id
            LEFT JOIN trip_preferences p ON p.trip_id=t.id
            LEFT JOIN cities origin ON origin.id=p.departure_city_id
            WHERE t.id=%s
        """, (DEFAULT_TRAVEL_PACE, trip_id)).fetchone()
        if not trip:
            return None
        transport = cursor.execute("""
            SELECT offer.*, first_leg.departure_timezone, last_leg.arrival_timezone,
                   first_leg.departure_latitude, first_leg.departure_longitude, segment_list.segments
            FROM transport_offers offer
            LEFT JOIN LATERAL (
                SELECT departure_timezone, departure_latitude, departure_longitude FROM transport_segments
                WHERE transport_offer_id=offer.id ORDER BY segment_order LIMIT 1
            ) first_leg ON true
            LEFT JOIN LATERAL (
                SELECT arrival_timezone FROM transport_segments
                WHERE transport_offer_id=offer.id ORDER BY segment_order DESC LIMIT 1
            ) last_leg ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object('transport_type', transport_type, 'operator', operator)
                                 ORDER BY segment_order) AS segments
                FROM transport_segments WHERE transport_offer_id=offer.id
            ) segment_list ON true
            WHERE offer.trip_id=%s AND offer.transport_type=ANY(%s) ORDER BY offer.id
        """, (trip_id, trip["modes"])).fetchall()
        hotels = cursor.execute("SELECT * FROM accommodation_offers WHERE trip_id=%s ORDER BY id", (trip_id,)).fetchall()
        places = cursor.execute("""
            SELECT p.id, p.city_id, p.name, p.description, p.latitude, p.longitude,
                   p.estimated_price, p.currency, p.opening_hours, p.fee, p.wikidata_id,
                   p.wikipedia, p.website_url, p.popularity_views, p.popularity_updated_at, p.tourism_metadata,
                   p.source, n.destination_id AS nearby_for, n.distance_m,
                   ARRAY(SELECT cat.id FROM place_categories pc JOIN categories cat ON cat.id=pc.category_id
                         WHERE pc.place_id=p.id ORDER BY cat.id) AS category_ids,
                   ARRAY(SELECT cat.name FROM place_categories pc JOIN categories cat ON cat.id=pc.category_id
                         WHERE pc.place_id=p.id ORDER BY cat.id) AS category_names
            FROM places p LEFT JOIN nearby_places n ON n.place_id=p.id AND n.destination_id=%s
            WHERE p.city_id=%s OR n.place_id IS NOT NULL ORDER BY p.id
        """, (trip["city_id"], trip["city_id"])).fetchall()
        return {"trip": trip, "transport": transport, "hotels": hotels, "places": places}

    def load(self, trip_id):
        with self.connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return self.snapshot(cursor, trip_id)

    def save(self, snapshot, plan):
        trip = snapshot["trip"]
        if plan.trip_id != trip["id"]:
            raise ValueError("Маршрут належить іншій подорожі.")
        if not plan.visits:
            return 0
        rows = self.validated_rows(snapshot, plan)
        with self.connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT id FROM trips WHERE id=%s FOR UPDATE", (trip["id"],))
            self.lock_places(cursor, trip["city_id"], rows)
            if self.snapshot(cursor, trip["id"]) != snapshot:
                raise ValueError("Дані подорожі змінилися, сформуйте маршрут ще раз.")
            # Старий CLI записує лише відвідування. Не відокремлюємо їх від вебпідсумку.
            if cursor.execute("SELECT to_regclass('public.trip_plan_results') AS plans").fetchone()["plans"]:
                published = cursor.execute("""
                    SELECT 1 FROM trip_plan_results WHERE trip_id=%s
                        AND (saved_at IS NOT NULL OR status IN ('pending','running'))
                """, (trip["id"],)).fetchone()
                if published:
                    raise ValueError("Оновіть цей план у вебзастосунку разом із бюджетом і рекомендаціями.")
            return self.replace_visits(cursor, trip["id"], rows)

    @staticmethod
    def lock_places(cursor, city_id, rows):
        ids = [row[0] for row in rows]
        if not ids:
            return
        places = cursor.execute("""
            SELECT id, city_id FROM places WHERE id=ANY(%s) ORDER BY id FOR SHARE
        """, (ids,)).fetchall()
        regional = [row["id"] for row in places if row["city_id"] != city_id]
        if len(places) != len(ids):
            raise ValueError("Відвідування не знайдено.")
        if regional:
            links = cursor.execute("""
                SELECT place_id FROM nearby_places
                WHERE destination_id=%s AND place_id=ANY(%s) ORDER BY place_id FOR SHARE
            """, (city_id, regional)).fetchall()
            if len(links) != len(regional):
                raise ValueError("Немає підтвердженого зв’язку з містом подорожі.")

    @staticmethod
    def replace_visits(cursor, trip_id, rows):
        previous = cursor.execute("""
            SELECT place_id, day_number, visit_order, visit_time, duration_minutes, estimated_cost, notes
            FROM trip_places WHERE trip_id=%s ORDER BY day_number, visit_order
        """, (trip_id,)).fetchall()
        if [tuple(row.values()) for row in previous] == rows:
            return 0
        cursor.execute("DELETE FROM trip_places WHERE trip_id=%s", (trip_id,))
        cursor.executemany("""
            INSERT INTO trip_places
                (trip_id, place_id, day_number, visit_order, visit_time, duration_minutes, estimated_cost, notes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
        """, ((trip_id, *row) for row in rows))
        return len(rows)

    @staticmethod
    def validated_rows(snapshot, plan):
        trip = snapshot["trip"]
        allowed = {place["id"] for place in snapshot["places"] if place["city_id"] == trip["city_id"]
                   or place.get("nearby_for") == trip["city_id"]}
        used = set()
        orders = defaultdict(int)
        rows = []
        previous_end = None
        for visit in sorted(plan.visits, key=lambda item: (item.day, item.order)):
            place_id = visit.place["id"]
            orders[visit.day] += 1
            local_start = datetime.combine(visit.date, visit.start)
            local_end = local_start + timedelta(minutes=visit.duration)
            if (place_id not in allowed or place_id in used or visit.order != orders[visit.day]
                    or not trip["start_date"] <= visit.date <= trip["end_date"]
                    or visit.day != (visit.date - trip["start_date"]).days + 1 or visit.duration < 1
                    or plan.city_start is None or plan.city_end is None
                    or local_start < plan.city_start or local_end > plan.city_end
                    or (previous_end is not None and local_start < previous_end)):
                raise ValueError("Маршрут містить несумісні або повторні відвідування.")
            # Технічні оцінки (рівень, перегляди) та службові фрази не потрапляють у текст для користувача.
            shown = [note for note in visit.notes if not note.startswith(HIDDEN_NOTES)]
            if visit.transfer_minutes:
                # Час рахується від попередньої точки дня: попереднього місця, а для першого — від житла чи центру міста.
                origin = "попереднього місця" if visit.order > 1 else "житла" if plan.hotel else "центру міста"
                shown.append(f"Дорога від {origin}: близько {visit.transfer_minutes} хв.")
            notes = " ".join((*shown, visit.cost.note))
            cost = visit.cost.value if visit.cost.currency == trip["currency"] else None
            rows.append((place_id, visit.day, visit.order, visit.start, visit.duration, cost, notes))
            used.add(place_id)
            previous_end = local_end
        return rows
