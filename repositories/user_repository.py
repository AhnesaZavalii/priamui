from db import get_connection
from models import User


VERIFICATION_COOLDOWN_SECONDS = 60


def create_user(name, email, password_hash):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO users (name, email, password_hash)
                VALUES (%s, %s, %s)
                RETURNING id, name, email, password_hash,
                          is_verified, verified_at;
            """, (name, email, password_hash))

            row = cursor.fetchone()

            return User(**row)


def get_user_by_email(email):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT id, name, email, password_hash,
                       is_verified, verified_at
                FROM users
                WHERE email = %s;
            """, (email,))

            row = cursor.fetchone()

            if row:
                return User(**row)

            return None


def get_user_by_id(user_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT id, name, email, password_hash,
                       is_verified, verified_at, verification_sent_at
                FROM users
                WHERE id = %s;
            """, (user_id,))

            row = cursor.fetchone()

            if row:
                return User(**row)

            return None


def verify_user_email(user_id, email):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET is_verified = TRUE,
                    verified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND email = %s
                  AND is_verified = FALSE;
            """, (user_id, email))

            return cursor.rowcount > 0

# Один UPDATE перевіряє інтервал і резервує надсилання.
def reserve_verification_email(user_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET verification_sent_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND is_verified = FALSE
                  AND (
                      verification_sent_at IS NULL
                      OR verification_sent_at <=
                          CURRENT_TIMESTAMP - make_interval(secs => %s)
                  );
            """, (user_id, VERIFICATION_COOLDOWN_SECONDS))

            return cursor.rowcount > 0

def reserve_password_reset_email(user_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET password_reset_sent_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND is_verified = TRUE
                  AND (
                      password_reset_sent_at IS NULL
                      OR password_reset_sent_at <=
                          CURRENT_TIMESTAMP - INTERVAL '60 seconds'
                  );
            """, (user_id,))

            return cursor.rowcount > 0

# Умова зі старим хешем не дає двічі використати токен.
def update_user_password(
    user_id,
    email,
    old_password_hash,
    new_password_hash
):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET password_hash = %s,
                    password_changed_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND email = %s
                  AND password_hash = %s
                  AND is_verified = TRUE;
            """, (
                new_password_hash,
                user_id,
                email,
                old_password_hash
            ))

            return cursor.rowcount > 0


def update_user_name(user_id, name):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users SET name = %s WHERE id = %s;
            """, (name, user_id))

            return cursor.rowcount > 0


# Умова зі старою адресою не дає застосувати посилання, видане для іншої пошти.
# Нова адреса вже підтверджена листом, тому акаунт лишається підтвердженим.
def update_user_email(user_id, old_email, new_email):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET email = %s,
                    is_verified = TRUE,
                    verified_at = COALESCE(verified_at, CURRENT_TIMESTAMP)
                WHERE id = %s
                  AND email = %s;
            """, (new_email, user_id, old_email))

            return cursor.rowcount > 0


# Той самий інтервал, що й для листа підтвердження, щоб не розсилати листи без обмежень.
def reserve_email_change(user_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE users
                SET verification_sent_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND (
                      verification_sent_at IS NULL
                      OR verification_sent_at <=
                          CURRENT_TIMESTAMP - make_interval(secs => %s)
                  );
            """, (user_id, VERIFICATION_COOLDOWN_SECONDS))

            return cursor.rowcount > 0
