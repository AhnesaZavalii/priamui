"""Фото профілю: один файл JPEG на користувача в папці instance/avatars (без змін у БД)."""

import os
from pathlib import Path

from flask import current_app

MAX_AVATAR_BYTES = 300_000


def avatar_path(user_id):
    return Path(current_app.instance_path) / "avatars" / f"{int(user_id)}.jpg"


def avatar_version(user_id):
    """Час зміни файлу або None, якщо фото немає. Використовується як параметр проти застарілого кешу."""
    try:
        return int(avatar_path(user_id).stat().st_mtime)
    except OSError:
        return None


def save_avatar(user_id, data):
    """Зберігає JPEG. Браузер стискає фото до квадрата 256 px; сервер усе одно перевіряє вміст."""
    if not data or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("Фото завелике. Оберіть менше зображення.")
    if not data.startswith(b"\xff\xd8\xff") or not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise ValueError("Підтримуються лише зображення JPEG, PNG або WebP.")
    path = avatar_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def delete_avatar(user_id):
    avatar_path(user_id).unlink(missing_ok=True)
