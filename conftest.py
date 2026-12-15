"""Безпечне середовище автоматичних тестів.

Тести не читають реальний .env, не звертаються до зовнішніх HTTP-сервісів і не
використовують робочу базу даних. Тестові DSN приймаються лише для баз `priamui_test_*`.
"""

import os
import smtplib
import warnings

import dotenv
import psycopg
from psycopg.conninfo import conninfo_to_dict
import requests

# config.py імпортується під час збирання тестів, тому підміна потрібна до цього моменту.
dotenv.load_dotenv = lambda *args, **kwargs: False


def blocked_request(*args, **kwargs):
    raise RuntimeError("Автоматичні тести не можуть виконувати реальні HTTP-запити.")


requests.adapters.HTTPAdapter.send = blocked_request


def blocked_smtp(*args, **kwargs):
    raise RuntimeError("Автоматичні тести не можуть надсилати електронні листи.")


smtplib.SMTP.__init__ = blocked_smtp
smtplib.SMTP_SSL.__init__ = blocked_smtp

original_connect = psycopg.connect


def guarded_connect(conninfo="", *args, **kwargs):
    """Дозволяє підключення лише до баз priamui_test_*. Робоча travel_planner недоступна."""
    database = kwargs.get("dbname") or (conninfo_to_dict(conninfo).get("dbname") if conninfo else None)
    if not database or not str(database).startswith("priamui_test_"):
        raise RuntimeError("Автоматичні тести не можуть підключатися до бази, яка не є priamui_test_*.")
    return original_connect(conninfo, *args, **kwargs)


psycopg.connect = guarded_connect

for name in [key for key in os.environ if key.endswith("_DSN") and key.startswith("PRIAMUI_")]:
    try:
        database = conninfo_to_dict(os.environ[name]).get("dbname", "")
    except Exception:
        database = ""
    if not database.startswith("priamui_test_"):
        del os.environ[name]
        warnings.warn(f"{name} не вказує на базу priamui_test_*. Змінну проігноровано.")
