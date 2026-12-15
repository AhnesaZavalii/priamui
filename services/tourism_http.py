import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests


class SourceError(Exception):
    def __init__(self, message, *, status=None, network=False, retry_after=0):
        super().__init__(message)
        self.status = status
        self.network = network
        self.retry_after = retry_after


OVERPASS_RETRY_STATUSES = (502, 503, 504)
PROJECT_URL = "https://github.com/AhnesaZavalii/priamui"
REQUEST_LIMIT = 48
# Запуск із Geoapify, WDQS і збагаченням потребує більшого загального бюджету.
WIKIDATA_REQUEST_LIMIT = 72
SERVICES = {
    "api.geoapify.com": "Geoapify",
    "query.wikidata.org": "WDQS",
    "www.wikidata.org": "Wikidata",
    "commons.wikimedia.org": "Wikimedia Commons",
    "wikimedia.org": "Pageviews",
    "en.wikipedia.org": "Wikipedia",
    "uk.wikipedia.org": "Wikipedia",
}


@dataclass
class HTTPAttempt:
    group: str
    url: str
    status: int | None
    seconds: float


class HideAPIKey(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        if "apikey=" in message.lower():
            record.msg = re.sub(r"(?i)(apikey=)[^&\s\"']+", r"\1[приховано]", message)
            record.args = ()
        return True


API_KEY_FILTER = HideAPIKey()


def clean_text(value, limit=1000):
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if value and len(value) <= limit and "\x00" not in value else None


def web_url(value, hosts=None):
    value = clean_text(value, 2048)
    if not value or any(char.isspace() for char in value) or "\\" in value:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme in ("https", "http") and url.hostname and not url.username
                and not url.password and (hosts is None or url.hostname in hosts)):
            return value
    except ValueError:
        pass
    return None


class TourismHTTP:
    def __init__(self, contact, *, session=None, pause=sleep, limit=REQUEST_LIMIT):
        if not re.fullmatch(r"[\x21-\x27\x2a-\x7e]{5,200}", contact) or not (
            contact.startswith("https://") or "@" in contact
        ):
            raise ValueError("Вкажіть контактний email або HTTPS-сторінку для User-Agent.")
        self.session = session if session is not None else requests.Session()
        self.pause = pause
        self.headers = {
            "User-Agent": f"Priamui/1.0 ({contact}) requests/{requests.__version__}",
            "Accept": "application/json",
        }
        self.request_count = 0
        self.request_counts = Counter()
        self.overpass_attempts = []
        self.limit = limit

    @property
    def remaining_requests(self):
        return self.limit - self.request_count

    def json(self, method, url, *, missing_ok=False, overpass_group=None, timeout=(5, 30),
             retry=True, **kwargs):
        has_api_key = "apiKey" in kwargs.get("params", {})
        if has_api_key:
            logging.getLogger("urllib3.connectionpool").addFilter(API_KEY_FILTER)
        retry_statuses = (429, 500, *OVERPASS_RETRY_STATUSES)
        headers = self.headers
        if has_api_key or overpass_group is not None:
            headers = {**headers, "User-Agent": f"Priamui/1.0 ({PROJECT_URL})"}
        if overpass_group is not None:
            retry_statuses = OVERPASS_RETRY_STATUSES
        service = "Overpass" if overpass_group is not None else SERVICES.get(urlsplit(url).hostname, "Інші")
        for attempt in range(2):
            if self.remaining_requests <= 0:
                raise SourceError(f"Досягнуто ліміту {self.limit} HTTP-запитів.")
            self.request_count += 1
            self.request_counts[service] += 1
            started = monotonic()
            status = None
            try:
                try:
                    response = self.session.request(
                        method, url, headers=headers, timeout=timeout, allow_redirects=False, **kwargs
                    )
                    status = response.status_code
                finally:
                    if overpass_group is not None:
                        self.overpass_attempts.append(HTTPAttempt(overpass_group, url, status, monotonic() - started))
            except (requests.Timeout, requests.ConnectionError):
                if retry and attempt == 0:
                    self.pause(1)
                    continue
                raise SourceError("Мережеве з’єднання або таймаут.", network=True) from None
            except requests.RequestException:
                raise SourceError("Не вдалося виконати HTTP-запит.") from None
            if missing_ok and status == 404:
                return None
            if status != 200:
                retry_after = response.headers.get("Retry-After")
                delay = retry_delay(retry_after) if retry_after else 0
                if retry and status in retry_statuses and attempt == 0 and delay <= 8:
                    self.pause(max(1, delay))
                    continue
                reason = f"HTTP {status}."
                if retry_after and (status == 429 or status in retry_statuses):
                    reason += f" Retry-After: {delay:.0f} с."
                raise SourceError(reason, status=status, retry_after=delay)

            try:
                result = response.json()
            except ValueError:
                if overpass_group is not None and response.headers.get("Content-Type", "").lower().startswith("text/html"):
                    raise SourceError("Overpass повернув HTML замість JSON.") from None
                raise SourceError("Некоректна відповідь JSON.") from None
            if not isinstance(result, dict) or "error" in result:
                raise SourceError("Джерело повернуло помилку або некоректні дані.")
            return result


def retry_delay(value):
    if not value:
        return 1
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 1
