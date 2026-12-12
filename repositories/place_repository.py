from psycopg.rows import dict_row

from services.overpass_service import Place, valid_coordinates
from services.place_service import OPTIONAL_FIELDS, matching_place, place_indexes


COLUMNS = ("city_id", "source", "external_id", "osm_type", "name", "latitude", "longitude",
           "updated_at", *OPTIONAL_FIELDS)
COALESCE_FIELDS = ("description", "address", "opening_hours", "fee", "website_url",
                   "wikidata_id", "wikipedia", "image_url", "image_license", "image_attribution")
UPDATES = ",\n".join(f"{column} = COALESCE(EXCLUDED.{column}, places.{column})"
                    for column in COALESCE_FIELDS)
UPSERT = f"""
    INSERT INTO places ({", ".join(COLUMNS)})
    VALUES ({", ".join("%(" + column + ")s" for column in COLUMNS)})
    ON CONFLICT (source, external_id) DO UPDATE SET
        name = EXCLUDED.name, latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude,
        updated_at = GREATEST(places.updated_at, EXCLUDED.updated_at),
        {UPDATES},
        popularity_views = CASE
          WHEN EXCLUDED.popularity_views IS NOT NULL AND EXCLUDED.popularity_updated_at IS NOT NULL
           AND (places.popularity_updated_at IS NULL
                OR EXCLUDED.popularity_updated_at >= places.popularity_updated_at)
          THEN EXCLUDED.popularity_views ELSE places.popularity_views END,
        popularity_updated_at = CASE WHEN EXCLUDED.popularity_views IS NOT NULL
          THEN GREATEST(places.popularity_updated_at, EXCLUDED.popularity_updated_at)
          ELSE places.popularity_updated_at END
    WHERE places.city_id = EXCLUDED.city_id
    RETURNING id
"""


class PlaceRepository:
    def __init__(self, connect):
        self.connect = connect

    def trip_city(self, trip_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return cursor.execute("""
                SELECT cities.id, cities.name, cities.latitude, cities.longitude, countries.code AS country_code,
                       ARRAY(SELECT category_id FROM trip_interests WHERE trip_id = trips.id) AS interests
                FROM trips JOIN cities ON cities.id = trips.city_id
                JOIN countries ON countries.id = cities.country_id
                WHERE trips.id = %s
            """, (trip_id,)).fetchone()

    def load(self, city_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return self._load(cursor, city_id)

    def _load(self, cursor, city_id):
        rows = cursor.execute("""
            SELECT places.*, ARRAY(SELECT category_id FROM place_categories
                                   WHERE place_id = places.id ORDER BY category_id) AS categories
            FROM places WHERE city_id = %s AND source IN (%s, %s)
            ORDER BY id
        """, (city_id, "osm", "geoapify")).fetchall()
        fields = ("categories", *(column for column in COLUMNS if column not in ("city_id", "source")))
        return [Place(**{key: set(row[key]) if key == "categories" else row[key] for key in fields})
                for row in rows if row["external_id"] and valid_coordinates(row["latitude"], row["longitude"])]

    def save(self, city_id, places):
        saved = skipped = 0
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            # Повторна перевірка дублювання під блокуванням міста без мережевих запитів.
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (81752, city_id))
            exact, by_qid = place_indexes(self._load(cursor, city_id))
            for place in places:
                identity = matching_place(place, exact, by_qid)
                values = {column: getattr(place, column) for column in COLUMNS
                          if column not in ("city_id", "source")}
                values["city_id"] = city_id
                if identity is not None and identity.external_id != place.external_id:
                    for column in ("external_id", "osm_type", "latitude", "longitude"):
                        values[column] = getattr(identity, column)
                # OSM-ідентичність спільна для Geoapify та Overpass.
                values["source"] = "osm" if values["osm_type"] else "geoapify"
                if not all(values[key] for key in ("image_url", "image_license", "image_attribution")):
                    for key in ("image_url", "image_license", "image_attribution"):
                        values[key] = None
                if values["popularity_updated_at"] is None:
                    values["popularity_views"] = None
                row = cursor.execute(UPSERT, values).fetchone()
                if row is None:
                    skipped += 1
                    continue
                if place.categories:
                    cursor.executemany("""
                        INSERT INTO place_categories (place_id, category_id) VALUES (%s, %s)
                        ON CONFLICT (place_id, category_id) DO NOTHING
                    """, [(row["id"], category_id) for category_id in sorted(place.categories)])
                if identity is None:
                    exact[place.external_id] = place
                    if place.wikidata_id:
                        by_qid[place.wikidata_id].append(place)
                saved += 1
        return saved, skipped
