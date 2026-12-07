from itsdangerous import URLSafeTimedSerializer
from itsdangerous import SignatureExpired, BadSignature
from config import Config
import hashlib
import hmac


def get_serializer():
    return URLSafeTimedSerializer(Config.SECRET_KEY)


# Генерація токена
def generate_verification_token(user):

    return get_serializer().dumps(
        {
            "user_id": user.id,
            "email": user.email
        },
        salt="email-verification"
    )


# Перевірка токена
def verify_email_token(token):

    try:
        data = get_serializer().loads(
            token,
            salt="email-verification",
            max_age=86400
        )

        if not isinstance(data, dict):
            return None

        if not isinstance(data.get("user_id"), int):
            return None

        if not isinstance(data.get("email"), str):
            return None

        return data

    except (SignatureExpired, BadSignature):
        return None

# Створення захищеного відбитка поточного хешу пароля
def password_fingerprint(password_hash):
    return hmac.new(
        Config.SECRET_KEY.encode(),
        password_hash.encode(),
        hashlib.sha256
    ).hexdigest()

# Генерація токена для відновлення пароля
def generate_reset_token(user):

    return get_serializer().dumps(
        {
            "user_id": user.id,
            "email": user.email,
            "fingerprint": password_fingerprint(user.password_hash)
        },
        salt="password-reset"
    )

# Перевірка токена відновлення пароля
def verify_reset_token(token):

    try:
        data = get_serializer().loads(
            token,
            salt="password-reset",
            max_age=1800
        )

        if not isinstance(data, dict):
            return None

        if not isinstance(data.get("user_id"), int):
            return None

        if not isinstance(data.get("email"), str):
            return None

        if not isinstance(data.get("fingerprint"), str):
            return None

        return data

    except (SignatureExpired, BadSignature):
        return None
