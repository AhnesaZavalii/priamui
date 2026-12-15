from db import get_connection


def list_categories():
    with get_connection() as connection:
        return connection.execute("""
            SELECT id, name, description FROM categories ORDER BY id
        """).fetchall()


def create_trip(user_id, form):
    with get_connection() as connection, connection.cursor() as cursor:
        return insert_trip(cursor, user_id, form)


def insert_trip(cursor, user_id, form):
    trip = cursor.execute("""
        INSERT INTO trips (user_id, city_id, start_date, end_date, budget, currency)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
    """, (
        user_id, form.city_id.data, form.start_date.data, form.end_date.data,
        form.budget.data, form.currency.data,
    )).fetchone()
    trip_id = trip["id"]
    insert_details(cursor, trip_id, form)
    return trip_id


def insert_details(cursor, trip_id, form):
    """Мандрівники, налаштування й інтереси подорожі (спільні для створення та редагування)."""
    travelers = [(trip_id, "adult", None)] * form.adults.data
    travelers.extend((trip_id, "child", age) for age in form.child_ages.data)
    cursor.executemany("""
        INSERT INTO travelers (trip_id, traveler_type, age) VALUES (%s, %s, %s)
    """, travelers)

    transport = form.transport_types.data if form.need_transport.data else []
    cursor.execute("""
        INSERT INTO trip_preferences (
            trip_id, need_accommodation, rooms_count, has_pets,
            need_flight, need_bus, need_train, departure_city_id, travel_pace
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (
        trip_id, form.need_accommodation.data,
        form.rooms_count.data if form.need_accommodation.data else None,
        form.has_pets.data, "flight" in transport, "bus" in transport,
        "train" in transport,
        form.departure_city_id.data if transport else None,
        form.travel_pace.data,
    ))

    if form.category_ids.data:
        cursor.executemany("""
            INSERT INTO trip_interests (trip_id, category_id) VALUES (%s, %s)
        """, ((trip_id, category_id) for category_id in dict.fromkeys(form.category_ids.data)))


def get_trip(trip_id, user_id):
    with get_connection() as connection:
        return connection.execute("""
            SELECT trips.id, trips.city_id, cities.country_id, trips.start_date, trips.end_date,
                   trips.end_date - trips.start_date + 1 AS days, trips.budget, trips.currency,
                   cities.name AS city_name, countries.name AS country_name,
                   departure.name AS departure_city_name, departure.country_id AS departure_country_id,
                   departure_country.name AS departure_country_name,
                   (SELECT row_to_json(preferences) FROM trip_preferences AS preferences
                    WHERE preferences.trip_id = trips.id) AS preferences,
                   ARRAY(SELECT age FROM travelers
                         WHERE trip_id = trips.id AND traveler_type = 'child' ORDER BY id) AS child_ages,
                   (SELECT COUNT(*) FROM travelers
                    WHERE trip_id = trips.id AND traveler_type = 'adult') AS adults,
                   ARRAY(SELECT category_id FROM trip_interests
                         WHERE trip_id = trips.id ORDER BY category_id) AS category_ids,
                   ARRAY(SELECT categories.name FROM trip_interests
                         JOIN categories ON categories.id = trip_interests.category_id
                         WHERE trip_id = trips.id ORDER BY category_id) AS category_names
            FROM trips
            JOIN cities ON cities.id = trips.city_id
            JOIN countries ON countries.id = cities.country_id
            LEFT JOIN trip_preferences ON trip_preferences.trip_id = trips.id
            LEFT JOIN cities AS departure ON departure.id = trip_preferences.departure_city_id
            LEFT JOIN countries AS departure_country ON departure_country.id = departure.country_id
            WHERE trips.id = %s AND trips.user_id = %s
        """, (trip_id, user_id)).fetchone()


def delete_trip(trip_id, user_id):
    """Видаляє подорож разом із пов'язаними даними (ON DELETE CASCADE). False, якщо подорожі немає в користувача."""
    with get_connection() as connection:
        return connection.execute("DELETE FROM trips WHERE id = %s AND user_id = %s", (trip_id, user_id)).rowcount == 1
