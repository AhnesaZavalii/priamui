from psycopg.rows import dict_row

from services.accommodation_service import (
    PROVIDER, AccommodationResult, Offer, Price, Stay, amenity_state,
)


OFFER_FIELDS = (
    "name", "accommodation_type", "description", "address", "latitude", "longitude",
    "rating", "reviews_count", "pet_friendly", "image_url", "booking_url", "website_url", "property_url",
)
COLUMNS = (
    "trip_id", "provider", "external_id", *OFFER_FIELDS, "amenities", "check_in", "check_out",
    "currency", "price_per_night", "total_price", "price_per_night_tax_status", "total_price_tax_status", "fetched_at",
)
INSERT_OFFER = f"""
    INSERT INTO accommodation_offers ({', '.join(COLUMNS)})
    VALUES ({', '.join(f'%({column})s' for column in COLUMNS)})
"""
UPDATE_OFFER = f"""
    UPDATE accommodation_offers
    SET {', '.join(f'{column} = %({column})s' for column in COLUMNS[2:])}
    WHERE id = %(id)s
"""


def saved_offer(row, prefix):
    key = row["external_id"][len(prefix):]
    amenities = tuple(row["amenities"] or ())
    return Offer(
        key=key, currency=row["currency"], property_token=key[2:] if key.startswith("p:") else None,
        **{column: row[column] for column in OFFER_FIELDS},
        amenities=amenities, child_friendly=amenity_state(amenities, (), "child"),
        nightly=Price(row["price_per_night"], row["price_per_night_tax_status"])
        if row["price_per_night"] is not None else None,
        total=Price(row["total_price"], row["total_price_tax_status"]) if row["total_price"] is not None else None,
    )


class AccommodationRepository:
    def __init__(self, connect):
        self.connect = connect

    @staticmethod
    def _trip(cursor, trip_id):
        row = cursor.execute("""
            SELECT cities.name AS city, countries.name AS country, cities.latitude, cities.longitude,
                   trips.start_date AS check_in, trips.end_date AS check_out, trips.budget, trips.currency,
                   COALESCE(preferences.need_accommodation, false) AS need_accommodation,
                   COALESCE(preferences.has_pets, false) AS has_pets, preferences.rooms_count,
                   guests.adults, guests.children_ages
            FROM trips
            JOIN cities ON cities.id = trips.city_id
            JOIN countries ON countries.id = cities.country_id
            LEFT JOIN trip_preferences AS preferences ON preferences.trip_id = trips.id
            CROSS JOIN LATERAL (
                SELECT COUNT(*) FILTER (WHERE traveler_type = 'adult') AS adults,
                       ARRAY_AGG(age ORDER BY id) FILTER (WHERE traveler_type = 'child') AS children_ages
                FROM travelers WHERE travelers.trip_id = trips.id
            ) AS guests
            WHERE trips.id = %s
        """, (trip_id,)).fetchone()
        if row:
            row["children_ages"] = tuple(row["children_ages"] or ())
            return Stay(**row)
        return None

    def trip(self, trip_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return self._trip(cursor, trip_id)

    @staticmethod
    def _records(cursor, trip_id, prefix):
        return cursor.execute("""
            SELECT * FROM accommodation_offers
            WHERE trip_id = %s AND provider = %s AND external_id LIKE %s
            ORDER BY fetched_at DESC, id
        """, (trip_id, PROVIDER, prefix + "%")).fetchall()

    def load(self, trip_id, stay):
        prefix = stay.cache_prefix()
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            rows = self._records(cursor, trip_id, prefix)
        if not rows:
            return None
        latest = rows[0]["fetched_at"]
        offers = {row["external_id"]: saved_offer(row, prefix) for row in rows if row["fetched_at"] == latest}
        return AccommodationResult(list(offers.values()), received=None, fetched_at=latest)

    def save(self, trip_id, stay, offers, fetched_at, *, original_stay=None):
        if not offers or fetched_at is None:
            return 0
        prefix = stay.cache_prefix()
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            # Схема не має UNIQUE за зовнішнім ID. Блокування серіалізує імпорт однієї подорожі.
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (81753, trip_id))
            cursor.execute("SELECT id FROM trips WHERE id = %s FOR UPDATE", (trip_id,))
            if self._trip(cursor, trip_id) != (original_stay or stay):
                raise ValueError("Параметри подорожі змінилися. Запустіть пошук ще раз.")
            rows = self._records(cursor, trip_id, "v1:")
            if any(row["external_id"].startswith(prefix) and row["fetched_at"] >= fetched_at for row in rows):
                return 0
            existing = {}
            for row in rows:
                # Той самий готель зберігає ID і вибір після зміни параметрів пошуку.
                key = row["external_id"].split(":", 2)[-1]
                previous = existing.get(key)
                if previous is None or (row["is_selected"] and not previous["is_selected"]):
                    existing[key] = row
            unique_offers = {offer.key: offer for offer in offers}
            for offer in unique_offers.values():
                external_id = prefix + offer.key
                values = {
                    **{column: getattr(offer, column) for column in OFFER_FIELDS},
                    "trip_id": trip_id, "provider": PROVIDER, "external_id": external_id,
                    "check_in": stay.check_in, "check_out": stay.check_out, "currency": offer.currency,
                    "amenities": list(offer.amenities) or None,
                    "price_per_night": offer.nightly.value if offer.nightly else None,
                    "price_per_night_tax_status": offer.nightly.basis if offer.nightly else None,
                    "total_price": offer.total.value if offer.total else None,
                    "total_price_tax_status": offer.total.basis if offer.total else None,
                    "fetched_at": fetched_at,
                }
                previous = existing.get(offer.key)
                if previous:
                    cursor.execute(UPDATE_OFFER, {**values, "id": previous["id"]})
                else:
                    cursor.execute(INSERT_OFFER, values)
            return len(unique_offers)
