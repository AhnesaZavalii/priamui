"""Завдання генерації, публікація і читання готового маршруту."""

from dataclasses import dataclass
import re
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from repositories.itinerary_repository import ItineraryRepository, cost_rows, evening_rows, plan_details
from services.place_quality import TYPES
from repositories.trip_repository import insert_details, insert_trip


def type_label(kind):
    """Коли опису немає, показуємо лише тип місця, визначений за даними (без вигаданих відомостей)."""
    label = TYPES.get(kind, ("",))[0] if kind != "other" else ""
    return label[:1].upper() + label[1:] if label else None


def split_price(notes):
    """Речення про вхід («Вхід: …») стоїть в кінці приміток. Показуємо його окремим рядком."""
    text, marker, price = (notes or "").rpartition("Вхід:")
    return text.strip(), (marker + price).strip() if marker else None


def short_description(text, limit=240):
    """Короткий опис із довідника. Англомовні й порожні описи не показуємо, текст не перекладаємо й не вигадуємо."""
    text = " ".join((text or "").split())
    if not re.search(r"[А-Яа-яІіЇїЄєҐґ]", text):
        return None
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "…", "!", "?")) else text + "."


@dataclass(frozen=True)
class Job:
    trip_id: int
    user_id: int
    attempt: UUID

    @property
    def params(self):
        return self.trip_id, self.user_id, self.attempt


# Сесійне блокування існує тільки поки живе окреме підключення виконавця.
# Для pending залишаємо час між фіксацією форми і стартом потоку.
INTERRUPTED = """
    (r.status = 'pending' AND r.queued_at < now() - interval '1 minute')
    OR (r.status = 'running' AND NOT EXISTS (
        SELECT 1 FROM pg_locks l
        WHERE l.locktype='advisory' AND l.granted AND l.classid=81755
          AND l.objid=r.trip_id::oid AND l.objsubid=2
          AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
    ))
"""
STATE = f"""
    SELECT r.attempt_id, r.stage, r.saved_at,
           CASE WHEN {INTERRUPTED} THEN 'failed' ELSE r.status END AS status
    FROM trip_plan_results r JOIN trips t ON t.id=r.trip_id
    WHERE r.trip_id=%s AND t.user_id=%s
"""
CURRENT_JOB = """
    r.trip_id=%s AND EXISTS (SELECT 1 FROM trips WHERE id=r.trip_id AND user_id=%s)
    AND r.attempt_id=%s
"""


class GenerationRepository:
    def __init__(self, connect):
        self.connect = connect

    def create(self, user_id, form, request_id):
        with self.connect() as conn, conn.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(81756, hashtext(%s))", (str(request_id),))
            previous = cursor.execute("""
                SELECT t.id, t.user_id FROM trips t JOIN trip_plan_results r ON r.trip_id=t.id
                WHERE r.request_id=%s
            """, (request_id,)).fetchone()
            if previous:
                if previous["user_id"] != user_id:
                    raise ValueError("Оновіть форму.")
                return previous["id"], None
            trip_id = insert_trip(cursor, user_id, form)
            job = Job(trip_id, user_id, uuid4())
            self._pending(cursor, job, request_id)
            return trip_id, job

    def update(self, trip_id, user_id, form):
        """Змінює параметри наявної подорожі на місці й готує нову генерацію. Старий план і пропозиції втрачають
        чинність, бо стосуються попередніх параметрів. None — подорожі немає в користувача, ValueError — вона планується."""
        with self.connect() as conn, conn.cursor() as cursor:
            if not cursor.execute("SELECT id FROM trips WHERE id=%s AND user_id=%s FOR UPDATE",
                                  (trip_id, user_id)).fetchone():
                return None
            state = cursor.execute(STATE, (trip_id, user_id)).fetchone()
            if state and state["status"] in ("pending", "running"):
                raise ValueError("Маршрут зараз формується.")
            # Порядок: спочатку результат (посилається на пропозиції), потім пропозиції й відвідування.
            for table in ("trip_plan_results", "trip_places", "transport_offers", "accommodation_offers",
                          "travelers", "trip_preferences", "trip_interests"):
                cursor.execute(f"DELETE FROM {table} WHERE trip_id=%s", (trip_id,))
            cursor.execute("""
                UPDATE trips SET city_id=%s, start_date=%s, end_date=%s, budget=%s, currency=%s, updated_at=now()
                WHERE id=%s
            """, (form.city_id.data, form.start_date.data, form.end_date.data, form.budget.data,
                  form.currency.data, trip_id))
            insert_details(cursor, trip_id, form)
            job = Job(trip_id, user_id, uuid4())
            self._pending(cursor, job, uuid4())
            return job

    def trip_cards(self, user_id):
        """Подорожі користувача для сторінки «Мої подорожі» зі станом плану й фото (лише з готового маршруту)."""
        with self.connect() as conn:
            return conn.execute(f"""
                SELECT t.id, t.start_date, t.end_date, t.end_date - t.start_date + 1 AS days,
                       c.name AS city_name, co.name AS country_name,
                       (SELECT count(*) FROM travelers WHERE trip_id=t.id) AS travelers,
                       CASE WHEN {INTERRUPTED} THEN 'failed' ELSE r.status END AS status,
                       r.result_status, r.saved_at, r.recommendations->'cover' AS cover,
                       (SELECT jsonb_build_object('image_url', p.image_url, 'image_license', p.image_license,
                                                  'image_attribution', p.image_attribution)
                        FROM trip_places v JOIN places p ON p.id=v.place_id
                        WHERE v.trip_id=t.id AND p.image_url IS NOT NULL AND p.image_license IS NOT NULL
                              AND p.image_attribution IS NOT NULL
                        ORDER BY v.day_number, v.visit_order LIMIT 1) AS visit_photo
                FROM trips t JOIN cities c ON c.id=t.city_id JOIN countries co ON co.id=c.country_id
                LEFT JOIN trip_plan_results r ON r.trip_id=t.id
                WHERE t.user_id=%s
                ORDER BY (t.end_date < CURRENT_DATE),
                         CASE WHEN t.end_date >= CURRENT_DATE THEN t.start_date END,
                         t.start_date DESC, t.id DESC
            """, (user_id,)).fetchall()

    @staticmethod
    def _pending(cursor, job, request_id):
        cursor.execute("""
            INSERT INTO trip_plan_results(trip_id, request_id, attempt_id, status, stage)
            VALUES (%s,%s,%s,'pending','queue')
            ON CONFLICT (trip_id) DO UPDATE SET attempt_id=excluded.attempt_id,
                status='pending', stage='queue', queued_at=now(), started_at=NULL, finished_at=NULL
        """, (job.trip_id, request_id, job.attempt))

    def retry(self, trip_id, user_id, expected_attempt):
        with self.connect() as conn, conn.cursor() as cursor:
            if not cursor.execute("SELECT id FROM trips WHERE id=%s AND user_id=%s FOR UPDATE",
                                  (trip_id, user_id)).fetchone():
                return None
            state = cursor.execute(STATE, (trip_id, user_id)).fetchone()
            if state:
                if state["status"] in ("pending", "running") or state["attempt_id"] != expected_attempt:
                    return None
            elif expected_attempt is not None:
                return None
            job = Job(trip_id, user_id, uuid4())
            self._pending(cursor, job, uuid4())
            return job

    def state(self, trip_id, user_id):
        with self.connect() as conn:
            return conn.execute(STATE, (trip_id, user_id)).fetchone()

    def recover(self):
        with self.connect() as conn:
            conn.execute(f"""
                UPDATE trip_plan_results r SET status='failed', stage='interrupted', finished_at=now()
                WHERE {INTERRUPTED}
            """)

    @staticmethod
    def start(conn, job):
        lock = conn.execute("SELECT pg_try_advisory_lock(81755,%s) AS acquired", (job.trip_id,)).fetchone()
        if not lock["acquired"]:
            return False
        return conn.execute(f"""
            UPDATE trip_plan_results r SET status='running', started_at=now(), stage='places'
            WHERE {CURRENT_JOB} AND status='pending' AND queued_at >= now() - interval '1 minute'
        """, job.params).rowcount == 1

    @staticmethod
    def stage(conn, job, stage):
        if not conn.execute(f"""
            UPDATE trip_plan_results r SET stage=%s WHERE {CURRENT_JOB} AND status='running'
        """, (stage, *job.params)).rowcount:
            raise ValueError("Спроба більше не активна.")

    def fail(self, job, stage):
        with self.connect() as conn:
            conn.execute(f"""
                UPDATE trip_plan_results r SET status='failed', stage=%s, finished_at=now()
                WHERE {CURRENT_JOB} AND status IN ('pending','running')
            """, (stage, *job.params))

    @staticmethod
    def lock_plan(cursor, job):
        return cursor.execute(f"""
            SELECT r.*, EXISTS(SELECT 1 FROM trip_places WHERE trip_id=r.trip_id) AS has_visits
            FROM trip_plan_results r JOIN trips t ON t.id=r.trip_id
            WHERE {CURRENT_JOB} AND r.status='running' FOR UPDATE OF t,r
        """, job.params).fetchone()

    @staticmethod
    def publish(cursor, job, snapshot, plan, status, warnings, cover=None):
        rows = ItineraryRepository.validated_rows(snapshot, plan)
        ItineraryRepository.lock_places(cursor, snapshot["trip"]["city_id"], rows)
        ItineraryRepository.replace_visits(cursor, job.trip_id, rows)
        costs = cost_rows(plan)
        evenings = evening_rows(plan)
        choices = {}
        for key, offer in (("outbound", plan.outbound), ("return", plan.returning), ("hotel", plan.hotel)):
            if offer:
                choices[key] = {
                    "manual": offer["is_selected"],
                    "conditional": (key == "hotel" or offer.get("pet_status") == "conditional"
                                    or offer.get("price_basis") not in ("group", "per_passenger")
                                    or offer.get("price") is None),
                    "fetched_at": offer["fetched_at"].isoformat(),
                }
                if key != "hotel":
                    choices[key].update(departure=offer["departure_local"].isoformat(timespec="minutes"),
                                        arrival=offer["arrival_local"].isoformat(timespec="minutes"))
        choices.update(plan_details(plan))
        if cover:
            choices["cover"] = cover
        updated = cursor.execute(f"""
            UPDATE trip_plan_results r SET status=%s, stage='done', result_status=%s,
                saved_at=statement_timestamp(), finished_at=statement_timestamp(),
                accommodation_id=%s, outbound_id=%s, return_id=%s, arrival_at=%s, departure_at=%s,
                city_start=%s, city_end=%s, known_cost=%s, estimated_cost=%s, reserve=%s, currency=%s,
                costs=%s, recommendations=%s, warnings=%s, evenings=%s
            WHERE {CURRENT_JOB} AND status='running'
        """, (status, status, plan.hotel and plan.hotel["id"], plan.outbound and plan.outbound["id"],
              plan.returning and plan.returning["id"], plan.arrival, plan.departure, plan.city_start, plan.city_end,
              plan.totals["відомо"], plan.totals["орієнтовно"], plan.totals["резерв"], snapshot["trip"]["currency"],
              Jsonb(costs), Jsonb(choices), Jsonb(warnings), Jsonb(evenings), *job.params))
        if updated.rowcount != 1:
            raise ValueError("Спроба застаріла.")

    def visit_rows(self, trip_id, user_id):
        """Поточні відвідування подорожі (для редагування маршруту)."""
        with self.connect() as conn:
            return conn.execute("""
                SELECT v.place_id, v.day_number, v.visit_order FROM trip_places v JOIN trips t ON t.id=v.trip_id
                WHERE v.trip_id=%s AND t.user_id=%s ORDER BY v.day_number, v.visit_order
            """, (trip_id, user_id)).fetchall()

    def save_edit(self, trip_id, user_id, snapshot, plan, before):
        """Зберігає ручну зміну: відвідування, витрати й складові розкладу. `before` — розклад, який бачив користувач."""
        rows = ItineraryRepository.validated_rows(snapshot, plan)
        with self.connect() as conn, conn.cursor() as cursor:
            state = cursor.execute("""
                SELECT r.status, r.recommendations FROM trip_plan_results r JOIN trips t ON t.id=r.trip_id
                WHERE r.trip_id=%s AND t.user_id=%s FOR UPDATE OF r
            """, (trip_id, user_id)).fetchone()
            if not state or state["status"] not in ("completed", "partial"):
                raise ValueError("Маршрут зараз перепланується. Спробуйте пізніше.")
            current = cursor.execute("""
                SELECT place_id, day_number FROM trip_places WHERE trip_id=%s ORDER BY day_number, visit_order
            """, (trip_id,)).fetchall()
            if [(row["place_id"], row["day_number"]) for row in current] != before:
                raise ValueError("Маршрут уже змінено в іншій вкладці. Оновіть сторінку.")
            ItineraryRepository.lock_places(cursor, snapshot["trip"]["city_id"], rows)
            ItineraryRepository.replace_visits(cursor, trip_id, rows)
            recommendations = dict(state["recommendations"], edited=True, **plan_details(plan))
            cursor.execute("""
                UPDATE trip_plan_results SET known_cost=%s, estimated_cost=%s, reserve=%s, costs=%s,
                    recommendations=%s, warnings=%s, evenings=%s WHERE trip_id=%s
            """, (plan.totals["відомо"], plan.totals["орієнтовно"], plan.totals["резерв"], Jsonb(cost_rows(plan)),
                  Jsonb(recommendations), Jsonb(plan.warnings), Jsonb(evening_rows(plan)), trip_id))

    def result(self, trip_id, user_id):
        with self.connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            args = (trip_id, user_id)
            state = conn.execute(STATE, args).fetchone()
            if not state or state["status"] in ("running", "pending"):
                return state
            result = conn.execute("""
                SELECT r.*, a.name AS hotel, a.check_in, a.check_out, a.total_price_tax_status,
                       a.address AS hotel_address, a.rating AS hotel_rating, a.reviews_count AS hotel_reviews,
                       a.price_per_night AS hotel_night_price, a.total_price AS hotel_total_price,
                       a.currency AS hotel_currency, a.image_url AS hotel_image, a.accommodation_type AS hotel_type,
                       a.booking_url AS hotel_booking_url, a.website_url AS hotel_website_url,
                       a.property_url AS hotel_property_url, a.amenities AS hotel_amenities,
                       a.latitude AS hotel_latitude, a.longitude AS hotel_longitude,
                       o.operator AS outbound_operator, o.transport_type AS outbound_mode,
                       o.departure_station AS outbound_from, o.arrival_station AS outbound_to,
                       o.duration_minutes AS outbound_minutes, o.stops AS outbound_stops, o.price AS outbound_price,
                       o.currency AS outbound_currency, o.price_basis AS outbound_basis,
                       o.travel_class AS outbound_class, o.booking_url AS outbound_booking_url,
                       o.search_url AS outbound_search_url,
                       b.operator AS return_operator, b.transport_type AS return_mode,
                       b.departure_station AS return_from, b.arrival_station AS return_to,
                       b.duration_minutes AS return_minutes, b.stops AS return_stops, b.price AS return_price,
                       b.currency AS return_currency, b.price_basis AS return_basis,
                       b.travel_class AS return_class, b.booking_url AS return_booking_url,
                       b.search_url AS return_search_url
                FROM trips t JOIN trip_plan_results r ON r.trip_id=t.id
                LEFT JOIN accommodation_offers a ON a.id=r.accommodation_id
                LEFT JOIN transport_offers o ON o.id=r.outbound_id
                LEFT JOIN transport_offers b ON b.id=r.return_id
                WHERE t.id=%s AND t.user_id=%s
            """, args).fetchone()
            result.update(state)
            result["visits"] = conn.execute("""
                SELECT v.day_number, v.visit_order, v.visit_time, v.duration_minutes, v.notes, v.estimated_cost,
                       p.id AS place_id, p.name, p.description, p.tourism_metadata->'summary' AS summary,
                       p.tourist_type, p.latitude, p.longitude, p.website_url, p.booking_url,
                       p.image_url, p.image_attribution, p.image_license,
                       ARRAY(SELECT c.name FROM place_categories pc JOIN categories c ON c.id=pc.category_id
                             WHERE pc.place_id=p.id ORDER BY c.id) AS category_names
                FROM trips t JOIN trip_places v ON t.id=v.trip_id
                JOIN places p ON p.id=v.place_id AND (p.city_id=t.city_id OR EXISTS (
                    SELECT 1 FROM nearby_places WHERE destination_id=t.city_id AND place_id=p.id
                ))
                WHERE t.id=%s AND t.user_id=%s ORDER BY v.day_number,v.visit_order
            """, args).fetchall()
            for visit in result["visits"]:
                # Опис зі статті Вікіпедії українською кращий за короткий підпис Wikidata.
                summary = visit.pop("summary") or {}
                kind = visit.pop("tourist_type")
                visit["description"] = summary.get("text") or short_description(visit["description"]) or type_label(kind)
                visit["description_url"] = summary.get("url") if summary.get("text") else None
                visit["notes"], visit["price"] = split_price(visit["notes"])
            names = conn.execute("""
                SELECT p.id, p.name FROM places p JOIN trips t ON p.city_id=t.city_id OR EXISTS (
                    SELECT 1 FROM nearby_places WHERE destination_id=t.city_id AND place_id=p.id
                )
                WHERE t.id=%s AND t.user_id=%s AND p.id=ANY(%s)
            """, (*args, [item["place_id"] for item in result["evenings"]])).fetchall()
            result["evening_names"] = {row["id"]: row["name"] for row in names}
            return result
