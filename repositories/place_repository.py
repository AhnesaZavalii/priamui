from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from psycopg.rows import dict_row

from services.overpass_service import Place, valid_coordinates
from services.geoapify_service import SEARCH_VERSION
from services.place_quality import assess
from services.place_service import DISCOVERY_TTL, OPTIONAL_FIELDS, matching_place, place_indexes


CHECKS = ("wikidata_checked_at", "pageviews_checked_at", "photo_checked_at", "assessed_at")
COLUMNS = ("city_id", "source", "external_id", "osm_type", "name", "latitude", "longitude",
           "updated_at", *OPTIONAL_FIELDS, *CHECKS, "tourism_metadata")
INSERT_FIELDS = (*COLUMNS, "tourist_type", "significance_tier", "significance_score")
COALESCE_FIELDS = ("description", "address", "opening_hours", "fee", "website_url",
                   "wikidata_id", "wikipedia", "image_url", "image_license", "image_attribution")
UPDATES = ",\n".join(f"{column} = COALESCE(EXCLUDED.{column}, places.{column})"
                    for column in COALESCE_FIELDS)
UPSERT = f"""
    INSERT INTO places ({", ".join(INSERT_FIELDS)})
    VALUES ({", ".join("%(" + column + ")s" for column in INSERT_FIELDS)})
    ON CONFLICT (source, external_id) DO UPDATE SET
        name = EXCLUDED.name, latitude = EXCLUDED.latitude, longitude = EXCLUDED.longitude,
        updated_at = GREATEST(places.updated_at, EXCLUDED.updated_at),
        {UPDATES},
        tourist_type = EXCLUDED.tourist_type,
        significance_tier = EXCLUDED.significance_tier,
        significance_score = EXCLUDED.significance_score,
        assessed_at = EXCLUDED.assessed_at,
        tourism_metadata = places.tourism_metadata || EXCLUDED.tourism_metadata,
        wikidata_checked_at = GREATEST(places.wikidata_checked_at, EXCLUDED.wikidata_checked_at),
        pageviews_checked_at = GREATEST(places.pageviews_checked_at, EXCLUDED.pageviews_checked_at),
        photo_checked_at = GREATEST(places.photo_checked_at, EXCLUDED.photo_checked_at),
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

    def city_names(self, city_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            return cursor.execute("""
                SELECT name, international_name, latitude, longitude FROM cities WHERE id = %s
            """, (city_id,)).fetchone()

    def city_cover(self, city_id):
        """Обкладинка з останньої подорожі до цього міста (це лише фото міста, без даних користувачів)."""
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute("""
                SELECT r.recommendations->'cover' AS cover
                FROM trip_plan_results r JOIN trips t ON t.id = r.trip_id
                WHERE t.city_id = %s AND r.recommendations ? 'cover' ORDER BY r.saved_at DESC LIMIT 1
            """, (city_id,)).fetchone()
        return row["cover"] if row else None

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

    def localities(self, city_id):
        with self.connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute("""
                SELECT c.id, c.name, c.international_name, c.geonames_id, c.latitude, c.longitude
                FROM cities c JOIN cities center ON c.country_id=center.country_id
                WHERE center.id=%s AND c.longitude IS NOT NULL
                    AND abs(c.latitude - center.latitude) < 0.65
            """, (city_id,)).fetchall()

    def search_is_current(self, city_id, radius, nearby_radius, now):
        with self.connect() as conn:
            return bool(conn.execute("""
                SELECT 1 FROM place_search_cache
                WHERE city_id=%s AND version=%s AND radius_m=%s AND nearby_radius_m=%s
                  AND searched_at BETWEEN %s AND %s
            """, (city_id, SEARCH_VERSION, radius, nearby_radius, now - DISCOVERY_TTL, now)).fetchone())

    def load(self, city_id):
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return self._load(cursor, city_id)

    def _load(self, cursor, city_id):
        rows = cursor.execute("""
            SELECT places.*, n.distance_m, ARRAY(SELECT category_id FROM place_categories
                                   WHERE place_id = places.id ORDER BY category_id) AS categories
            FROM places LEFT JOIN nearby_places n ON n.place_id=places.id AND n.destination_id=%s
            WHERE (places.city_id=%s OR n.place_id IS NOT NULL) AND source IN (%s, %s, %s)
            ORDER BY places.id
        """, (city_id, city_id, "osm", "geoapify", "wikidata")).fetchall()
        fields = ("categories", *(column for column in COLUMNS if column not in ("city_id", "source")))
        result = []
        for row in rows:
            if not row["external_id"] or not valid_coordinates(row["latitude"], row["longitude"]):
                continue
            meta = row["tourism_metadata"]
            result.append(Place(**{key: set(row[key]) if key == "categories" else row[key] for key in fields},
                                city_id=row["city_id"], distance_m=row["distance_m"], storage_source=row["source"],
                                discovery_source=meta.get("provider", "overpass"),
                                name_uk=meta.get("name_uk", False), description_language=meta.get("language")))
        return result

    def save(self, city_id, places, *, search=None, now=None):
        now = now or datetime.now(timezone.utc)
        saved = skipped = 0
        with self.connect() as connection, connection.cursor(row_factory=dict_row) as cursor:
            # Повторна перевірка дублювання під блокуванням міста без мережевих запитів.
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", (81752, city_id))
            exact, by_qid = place_indexes(self._load(cursor, city_id))
            # Для міста-сусіда також перевіряємо вже наявні там OSM ID і QID.
            for other in sorted({p.city_id for p in places if p.city_id and p.city_id != city_id}):
                for existing in self._load(cursor, other):
                    if existing.external_id not in exact and existing.city_id == other:
                        exact[existing.external_id] = existing
                        if existing.wikidata_id:
                            by_qid[existing.wikidata_id].append(existing)
            for place in places:
                identity = matching_place(place, exact, by_qid)
                owner = place.city_id or city_id
                if (identity and identity.city_id and identity.city_id != owner
                        or owner != city_id and place.distance_m is None):
                    skipped += 1
                    continue
                values = {column: getattr(place, column) for column in COLUMNS
                          if column not in ("city_id", "source")}
                values["city_id"] = owner
                quality = assess(place, now)
                meta = dict(place.tourism_metadata, provider=place.discovery_source, name_uk=place.name_uk)
                if place.description_language:
                    meta["language"] = place.description_language
                values.update(tourism_metadata=Jsonb(meta), tourist_type=quality.kind,
                              significance_tier=quality.tier, significance_score=quality.score, assessed_at=now)
                if identity is not None and identity.external_id != place.external_id:
                    for column in ("external_id", "osm_type", "latitude", "longitude"):
                        values[column] = getattr(identity, column)
                # OSM-ідентичність спільна для Geoapify та Overpass.
                # Старе джерело зберігаємо навіть у записі без osm_type.
                source = identity.storage_source if identity else place.storage_source
                values["source"] = source or ("osm" if values["osm_type"] else
                                              "wikidata" if place.external_id.startswith("wd:") else "geoapify")
                if not all(values[key] for key in ("image_url", "image_license", "image_attribution")):
                    for key in ("image_url", "image_license", "image_attribution"):
                        values[key] = None
                if values["popularity_updated_at"] is None:
                    values["popularity_views"] = None
                row = cursor.execute(UPSERT, values).fetchone()
                if row is None:
                    skipped += 1
                    continue
                if owner != city_id:
                    cursor.execute("""
                        INSERT INTO nearby_places(destination_id, place_id, distance_m)
                        VALUES (%s,%s,%s) ON CONFLICT (destination_id,place_id) DO UPDATE
                        SET distance_m=EXCLUDED.distance_m, verified_at=CURRENT_TIMESTAMP
                    """, (city_id, row["id"], place.distance_m))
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
            if search and saved:
                cursor.execute("""
                    INSERT INTO place_search_cache(city_id, version, radius_m, nearby_radius_m, searched_at)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT (city_id) DO UPDATE SET
                    version=EXCLUDED.version, radius_m=EXCLUDED.radius_m,
                    nearby_radius_m=EXCLUDED.nearby_radius_m, searched_at=EXCLUDED.searched_at
                """, (city_id, SEARCH_VERSION, *search, now))
        return saved, skipped
