from datetime import datetime

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from services.airport_service import Airport, City
from services.flight_service import DIRECTIONS, SOURCE, FlightOffer, FlightResult, FlightTrip, Segment, zone
from services.omio_service import SOURCE as OMIO_SOURCE, GroundOffer, GroundResult, GroundTrip, OmioPlace, ranked_offers
from services.transport_models import Station


OFFER_FIELDS = (
    "trip_id", "external_id", "transport_type", "direction", "departure_city_id", "arrival_city_id",
    "departure_station", "arrival_station", "departure_time", "arrival_time", "duration_minutes", "stops",
    "operator", "operator_logo", "price", "currency", "travel_class", "price_basis", "search_url", "source", "fetched_at",
)
SEGMENT_FIELDS = (
    "transport_offer_id", "segment_order", "transport_type", "departure_city", "arrival_city",
    "departure_station", "arrival_station", "departure_latitude", "departure_longitude", "arrival_latitude",
    "arrival_longitude", "departure_time", "arrival_time", "departure_timezone", "arrival_timezone",
    "duration_minutes", "operator", "service_number", "operator_logo", "travel_class",
)


def placeholders(columns):
    return ", ".join(f"%({column})s" for column in columns)


def offer_statements(fields):
    insert = f"""
        INSERT INTO transport_offers ({", ".join(fields)})
        VALUES ({placeholders(fields)}) RETURNING id
    """
    update = f"""
        UPDATE transport_offers SET {", ".join(f"{column} = %({column})s" for column in fields[1:])}
        WHERE id = %(id)s RETURNING id
    """
    return insert, update


FLIGHT_STATEMENTS = offer_statements(OFFER_FIELDS)
GROUND_STATEMENTS = offer_statements(OFFER_FIELDS + ("tickets_left", "pet_friendly", "booking_url", "provider_details"))
UPSERT_SEGMENT = f"""
    INSERT INTO transport_segments ({", ".join(SEGMENT_FIELDS)})
    VALUES ({placeholders(SEGMENT_FIELDS)})
    ON CONFLICT (transport_offer_id, segment_order) DO UPDATE SET
    {", ".join(f"{column} = EXCLUDED.{column}" for column in SEGMENT_FIELDS[2:])}
"""


def timezone_id(airport, timestamp):
    if airport.timezone and zone(airport.timezone):
        return airport.timezone
    offset = timestamp.strftime("%z")
    return offset[:3] + ":" + offset[3:]


def segment_values(segment):
    values = {"duration_minutes": segment.duration, "operator": segment.operator,
              "service_number": segment.service_number, "operator_logo": segment.logo,
              "travel_class": segment.travel_class}
    for side, airport, timestamp in (("departure", segment.origin, segment.departure),
                                     ("arrival", segment.destination, segment.arrival)):
        values.update({
            f"{side}_city": airport.city, f"{side}_station": airport.name if isinstance(airport, Station) else airport.code,
            f"{side}_time": timestamp,
            f"{side}_latitude": airport.latitude, f"{side}_longitude": airport.longitude,
            f"{side}_timezone": timezone_id(airport, timestamp),
        })
    return values


def station_label(point):
    return point.name if isinstance(point, Station) else point.code


def offer_values(trip, offer):
    departure, arrival = (trip.origin, trip.destination) if offer.direction == "outbound" else (trip.destination, trip.origin)
    first, last = offer.segments[0], offer.segments[-1]
    values = {
        "direction": offer.direction, "departure_city_id": departure.id, "arrival_city_id": arrival.id,
        "departure_station": station_label(first.origin), "arrival_station": station_label(last.destination),
        "departure_time": first.departure, "arrival_time": last.arrival,
        "duration_minutes": offer.duration, "stops": offer.stops, "operator": offer.operator,
        "operator_logo": offer.logo, "price": offer.price, "currency": offer.currency,
        "travel_class": offer.travel_class, "price_basis": offer.price_basis, "search_url": offer.search_url,
    }
    return offer.key, values, [segment_values(segment) for segment in offer.segments]


def ground_values(trip, offer, places):
    key, values, segments = offer_values(trip, offer)
    values.update({
        "tickets_left": offer.tickets_left, "pet_friendly": offer.pet_friendly, "booking_url": offer.booking_url,
        "provider_details": Jsonb({**offer.details, "segment_count": len(segments),
                                   "places": [vars(place) if place else None for place in places]}),
    })
    return key, values, [{**fields, "transport_type": segment.mode} for fields, segment in zip(segments, offer.segments)]


def read_ground_segment(row):
    stations, times = [], []
    for side in ("departure", "arrival"):
        timezone = row[f"{side}_timezone"]
        tz = zone(timezone)
        if not tz:
            raise ValueError("У кешованого сегмента немає часового поясу.")
        stations.append(Station(None, row[f"{side}_station"], row[f"{side}_city"], row[f"{side}_latitude"],
                                row[f"{side}_longitude"], timezone))
        times.append(row[f"{side}_time"].astimezone(tz))
    return Segment(*stations, *times, row["duration_minutes"], row["operator"], row["operator_logo"],
                   row["service_number"], row["travel_class"], row["transport_type"])


def ground_revision(row):
    empty_at = (row["provider_details"] or {}).get("empty_search_at")
    return datetime.fromisoformat(empty_at) if empty_at else row["fetched_at"]


def read_segment(row, catalogue):
    airports, times = [], []
    for side in ("departure", "arrival"):
        code = row[f"{side}_station"]
        timezone = row[f"{side}_timezone"]
        tz = zone(timezone)
        if not tz:
            raise ValueError("У кешованого сегмента немає підтвердженого часового поясу.")
        known = catalogue.get(code)
        airports.append(Airport(code, known.name if known else code, row[f"{side}_city"],
                                known.country_code if known else "", row[f"{side}_latitude"],
                                row[f"{side}_longitude"], timezone))
        times.append(row[f"{side}_time"].astimezone(tz))
    return Segment(*airports, *times, row["duration_minutes"], row["operator"], row["operator_logo"],
                   row["service_number"], row["travel_class"])


class TransportRepository:
    def __init__(self, connect):
        self.connect = connect

    @staticmethod
    def _trip(cursor, trip_id, *, ground=False):
        row = cursor.execute("""
            SELECT trips.start_date, trips.end_date, trips.budget, trips.currency,
                   COALESCE(p.need_flight, false) AS need_flight, COALESCE(p.has_pets, false) AS has_pets,
                   COALESCE(p.need_train, false) AS need_train, COALESCE(p.need_bus, false) AS need_bus,
                   guests.adults, guests.children_ages,
                   origin.id AS origin_id, origin.name AS origin_name, origin.latitude AS origin_latitude,
                   origin.longitude AS origin_longitude, origin_country.name AS origin_country,
                   origin_country.code AS origin_country_code,
                   to_jsonb(origin)->>'international_name' AS origin_international_name,
                   destination.id AS destination_id, destination.name AS destination_name,
                   destination.latitude AS destination_latitude, destination.longitude AS destination_longitude,
                   destination_country.name AS destination_country, destination_country.code AS destination_country_code,
                   to_jsonb(destination)->>'international_name' AS destination_international_name
            FROM trips
            JOIN cities destination ON destination.id = trips.city_id
            JOIN countries destination_country ON destination_country.id = destination.country_id
            LEFT JOIN trip_preferences p ON p.trip_id = trips.id
            LEFT JOIN cities origin ON origin.id = p.departure_city_id
            LEFT JOIN countries origin_country ON origin_country.id = origin.country_id
            CROSS JOIN LATERAL (
                SELECT COUNT(*) FILTER (WHERE traveler_type = 'adult') AS adults,
                       ARRAY_AGG(age ORDER BY id) FILTER (WHERE traveler_type = 'child') AS children_ages
                FROM travelers WHERE travelers.trip_id = trips.id
            ) guests
            WHERE trips.id = %s
        """, (trip_id,)).fetchone()
        if not row:
            return None
        city_fields = ("name", "country", "country_code", "latitude", "longitude", "id")
        cities = {side: City(**{field: row[f"{side}_{field}"] for field in city_fields},
                             international_name=row[f"{side}_international_name"] if ground else None)
                  if row[f"{side}_id"] is not None else None for side in ("origin", "destination")}
        details = dict(**cities, start_date=row["start_date"], end_date=row["end_date"], adults=row["adults"],
                       children_ages=tuple(row["children_ages"] or ()), currency=row["currency"],
                       has_pets=row["has_pets"], budget=row["budget"])
        if ground:
            return GroundTrip(**details, need_train=row["need_train"], need_bus=row["need_bus"])
        return FlightTrip(**details, need_flight=row["need_flight"])

    def trip(self, trip_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return self._trip(cursor, trip_id)

    def ground_trip(self, trip_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return self._trip(cursor, trip_id, ground=True)

    @staticmethod
    def _offers(cursor, trip_id, transport_type, source, prefix):
        return cursor.execute("""
            SELECT * FROM transport_offers
            WHERE trip_id = %s AND transport_type = %s AND source = %s AND external_id LIKE %s
            ORDER BY fetched_at DESC, id
        """, (trip_id, transport_type, source, prefix + "%")).fetchall()

    def _latest_batch(self, trip_id, modes, source, prefix):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            records = [row for mode in modes for row in self._offers(cursor, trip_id, mode, source, prefix)]
            if not records:
                return None, [], []
            revision = ground_revision if source == OMIO_SOURCE else lambda row: row["fetched_at"]
            newest = max(map(revision, records))
            latest = [row for row in records if row["fetched_at"] == newest]
            if not latest:
                return newest, [], []
            rows = cursor.execute("""
                SELECT * FROM transport_segments WHERE transport_offer_id = ANY(%s)
                ORDER BY transport_offer_id, segment_order
            """, ([row["id"] for row in latest],)).fetchall()
        return newest, latest, rows

    def load_flights(self, trip_id, trip, catalogue):
        prefix = trip.cache_prefix()
        newest, latest, rows = self._latest_batch(trip_id, ("flight",), SOURCE, prefix)
        segments = {}
        for row in rows:
            if row["transport_type"] == "flight":
                try:
                    leg = read_segment(row, catalogue)
                except ValueError:
                    continue
                segments.setdefault(row["transport_offer_id"], []).append(leg)

        result = FlightResult(fetched_at=newest)
        endpoints = ({}, {})
        for row in latest:
            legs = tuple(segments.get(row["id"], ()))
            if len(legs) != row["stops"] + 1:
                continue
            direction = row["direction"]
            offer = FlightOffer(
                row["external_id"][len(prefix):], direction, legs, row["duration_minutes"], row["currency"],
                row["price"], row["price_basis"], row["operator"], row["operator_logo"],
                row["travel_class"], row["search_url"],
            )
            result.offers[direction].append(offer)
            first, last = legs[0].origin, legs[-1].destination
            index = DIRECTIONS.index(direction)
            endpoints[index][first.code] = first
            endpoints[1-index][last.code] = last
        result.airports = tuple(tuple(airports.values()) for airports in endpoints)
        return result if any(result.offers.values()) else None

    def load_ground(self, trip_id, trip, adult_age, limit):
        prefix = trip.cache_prefix(adult_age, limit)
        newest, latest, rows = self._latest_batch(trip_id, trip.modes, OMIO_SOURCE, prefix)
        segments = {}
        for row in rows:
            if row["transport_type"] in trip.modes:
                try:
                    leg = read_ground_segment(row)
                except ValueError:
                    continue
                segments.setdefault(row["transport_offer_id"], []).append(leg)
        result = GroundResult(fetched_at=newest)
        for row in latest:
            details = row["provider_details"] or {}
            legs = tuple(segments.get(row["id"], ()))
            if not legs or len(legs) != details.get("segment_count"):
                continue
            direction = row["direction"]
            if not result.places:
                result.places = tuple(OmioPlace(**place) if place else None for place in details.get("places", ()))
            result.offers[direction].append(GroundOffer(
                row["external_id"][len(prefix):], row["transport_type"], direction, legs, row["duration_minutes"],
                row["stops"], row["currency"], row["price"], row["price_basis"], row["operator"],
                row["operator_logo"], row["travel_class"], row["tickets_left"], row["pet_friendly"],
                row["search_url"], row["booking_url"], details,
            ))
        result.offers = {direction: ranked_offers(offers, trip) for direction, offers in result.offers.items()}
        return result if any(result.offers.values()) or (newest and not latest) else None

    def save_flights(self, trip_id, trip, result):
        if not result.fetched_at or result.errors or result.status != "оновлено" or not any(result.offers.values()):
            return 0, 0
        records = [offer_values(trip, offer) for offers in result.offers.values() for offer in offers]
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (81754, trip_id))
            cursor.execute("SELECT id FROM trips WHERE id = %s FOR UPDATE", (trip_id,))
            if self._trip(cursor, trip_id) != trip:
                raise ValueError("Параметри подорожі змінилися. Запустіть пошук ще раз.")
            return self._save_batch(cursor, trip_id, "flight", SOURCE, trip.cache_prefix(), records, result.fetched_at)

    def save_ground(self, trip_id, trip, result, adult_age, limit):
        if (not result.fetched_at or result.errors
                or result.status not in ("оновлено", "немає сумісної пари для поїздки одним днем")):
            return 0, 0
        prefix = trip.cache_prefix(adult_age, limit)
        offers = [offer for batch in result.offers.values() for offer in batch]
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (81754, trip_id))
            cursor.execute("SELECT id FROM trips WHERE id = %s FOR UPDATE", (trip_id,))
            if self._trip(cursor, trip_id, ground=True) != trip:
                raise ValueError("Параметри подорожі змінилися. Запустіть пошук ще раз.")
            if any(ground_revision(row) >= result.fetched_at for mode in trip.modes
                   for row in self._offers(cursor, trip_id, mode, OMIO_SOURCE, prefix)):
                return 0, 0
            if not offers:
                # Успішна порожня відповідь закриває стару вибірку, зберігаючи самі пропозиції.
                cursor.execute("""
                    UPDATE transport_offers
                    SET provider_details = jsonb_set(COALESCE(provider_details, '{}'::jsonb),
                                                     '{empty_search_at}', to_jsonb(%s::text))
                    WHERE trip_id = %s AND transport_type = ANY(%s) AND source = %s AND external_id LIKE %s
                """, (result.fetched_at.isoformat(), trip_id, list(trip.modes), OMIO_SOURCE, prefix + "%"))
                return 0, 0
            offer_count = segment_count = 0
            for mode in trip.modes:
                records = [ground_values(trip, offer, result.places) for offer in offers if offer.mode == mode]
                saved_offers, saved_segments = self._save_batch(
                    cursor, trip_id, mode, OMIO_SOURCE, prefix, records, result.fetched_at,
                )
                offer_count += saved_offers
                segment_count += saved_segments
            return offer_count, segment_count

    def _save_batch(self, cursor, trip_id, transport_type, source, prefix, records, fetched_at):
        # Спільний запис пропозиції та сегментів для кожного виду транспорту й джерела.
        previous = self._offers(cursor, trip_id, transport_type, source, "v1:")
        if any(row["external_id"].startswith(prefix) and row["fetched_at"] >= fetched_at for row in previous):
            return 0, 0
        by_key = {}
        for row in previous:
            key = (row["direction"], row["external_id"].split(":", 2)[-1])
            existing = by_key.get(key)
            if existing is None or (row["is_selected"] and not existing["is_selected"]):
                by_key[key] = row
        unique = {(values["direction"], key): (values, segments) for key, values, segments in records}
        insert, update = GROUND_STATEMENTS if source == OMIO_SOURCE else FLIGHT_STATEMENTS
        segment_count = 0
        for (direction, key), (values, segments) in unique.items():
            params = {**values, "trip_id": trip_id, "transport_type": transport_type, "source": source,
                      "external_id": prefix + key, "fetched_at": fetched_at}
            existing = by_key.get((direction, key))
            if existing:
                offer_id = cursor.execute(update, {**params, "id": existing["id"]}).fetchone()["id"]
            else:
                offer_id = cursor.execute(insert, params).fetchone()["id"]
            for order, segment in enumerate(segments, 1):
                cursor.execute(UPSERT_SEGMENT, {**segment, "transport_offer_id": offer_id,
                                               "segment_order": order,
                                               "transport_type": segment.get("transport_type", transport_type)})
                segment_count += 1
        return len(unique), segment_count
