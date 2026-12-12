import logging
import re
from decimal import Decimal

import requests


ENDPOINT = "https://serpapi.com/search.json"


class SerpApiError(Exception):
    pass


class RedactKey(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        if "api_key=" in message.lower():
            record.msg = re.sub(r"(?i)(api_key=)[^&\s\"']+", r"\1[приховано]", message)
            record.args = ()
        return True


KEY_FILTER = RedactKey()


class SerpApiClient:
    def __init__(self, api_key, *, session):
        self._api_key = api_key
        self.session = session
        self.request_count = 0

    def search(self, engine, parameters):
        if not isinstance(self._api_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", self._api_key):
            raise SerpApiError("Задайте SERPAPI_API_KEY у середовищі.")
        logging.getLogger("urllib3.connectionpool").addFilter(KEY_FILTER)
        self.request_count += 1
        try:
            response = self.session.get(
                ENDPOINT, params={**parameters, "engine": engine, "api_key": self._api_key},
                headers={"Accept": "application/json"}, timeout=(5, 25), allow_redirects=False,
            )
        except requests.RequestException:
            raise SerpApiError("SerpApi тимчасово недоступна або не відповіла вчасно.") from None
        status = response.status_code
        if status == 429:
            raise SerpApiError("SerpApi обмежила запити або вичерпано квоту (HTTP 429).")
        if status in (401, 403):
            raise SerpApiError(f"SerpApi відхилила доступ (HTTP {status}). Перевірте ключ і тариф.")
        if status != 200:
            raise SerpApiError(f"SerpApi повернула HTTP {status}.")
        try:
            payload = response.json(parse_float=Decimal)
        except ValueError:
            raise SerpApiError("SerpApi повернула некоректний JSON.") from None
        if not isinstance(payload, dict):
            raise SerpApiError("SerpApi повернула некоректну відповідь.")
        if payload.get("error"):
            message = str(payload["error"]).casefold()
            if any(note in message for note in ("quota", "run out of searches", "search limit", "credits")):
                raise SerpApiError("Вичерпано квоту SerpApi.")
            raise SerpApiError("SerpApi повідомила про помилку пошуку.")
        metadata = payload.get("search_metadata")
        if isinstance(metadata, dict) and metadata.get("status") not in (None, "Success"):
            raise SerpApiError("SerpApi не завершила пошук.")
        return payload
