from db import get_connection


LOCATION_LIMIT = 20
MAX_QUERY_LENGTH = 100
MAX_DATABASE_ID = 2_147_483_647


def search_pattern(query):
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def search_countries(query):
    pattern = search_pattern(query)
    with get_connection() as connection:
        return connection.execute("""
            SELECT id, name, code
            FROM countries
            WHERE code <> 'CS'
              AND EXISTS (SELECT 1 FROM cities WHERE cities.country_id = countries.id)
              AND (name ILIKE %s ESCAPE '!' OR code ILIKE %s ESCAPE '!')
            ORDER BY (code = UPPER(%s)) DESC, name, id
            LIMIT %s
        """, (pattern, pattern, query, LOCATION_LIMIT)).fetchall()


def search_cities(country_id, query):
    with get_connection() as connection:
        return connection.execute("""
            SELECT id, name, latitude, longitude
            FROM cities
            WHERE country_id = %s AND name ILIKE %s ESCAPE '!'
              AND EXISTS (SELECT 1 FROM countries WHERE id = cities.country_id AND code <> 'CS')
            ORDER BY name, id
            LIMIT %s
        """, (country_id, search_pattern(query), LOCATION_LIMIT)).fetchall()


def city_belongs_to_country(country_id, city_id):
    with get_connection() as connection:
        return connection.execute("""
            SELECT 1 FROM cities JOIN countries ON countries.id = cities.country_id
            WHERE cities.id = %s AND cities.country_id = %s AND countries.code <> 'CS'
        """, (city_id, country_id)).fetchone() is not None
