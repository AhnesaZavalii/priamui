from datetime import timedelta, timezone
from urllib.parse import quote, unquote, urlsplit

from services.tourism_http import SourceError, web_url


ENDPOINT = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article"


def previous_months(today):
    first_current = today.replace(day=1)
    end = first_current - timedelta(days=1)
    month = first_current
    starts = []
    for _ in range(3):
        month = (month - timedelta(days=1)).replace(day=1)
        starts.insert(0, month)
    return starts, end


def english_article(value):
    url = web_url(value, {"en.wikipedia.org"})
    if url:
        path = urlsplit(url).path
        if path.startswith("/wiki/") and len(path) > 6:
            return unquote(path[6:]).replace(" ", "_")
    return None


def needs_views(updated, today):
    if updated is None:
        return True
    if updated.tzinfo:
        updated = updated.astimezone(timezone.utc)
    return (updated.year, updated.month) != (today.year, today.month)


def fetch_views(http, article, today, *, retry=True):
    months, end = previous_months(today)
    start_token = months[0].strftime("%Y%m%d") + "00"
    end_token = end.strftime("%Y%m%d") + "00"
    title = quote(article.replace(" ", "_"), safe="")
    url = f"{ENDPOINT}/en.wikipedia/all-access/user/{title}/monthly/{start_token}/{end_token}"
    data = http.json("GET", url, missing_ok=True, retry=retry)
    if data is None:
        return None
    items = data.get("items")
    if not isinstance(items, list):
        raise SourceError("Pageviews не повернув список місяців.")
    expected = {month.strftime("%Y%m%d") + "00" for month in months}
    counts = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        timestamp = item.get("timestamp")
        views = item.get("views")
        if (not isinstance(timestamp, str) or timestamp not in expected or timestamp in counts
                or type(views) is not int or not 0 <= views <= 2**63 - 1):
            return None
        counts[timestamp] = views
    total = sum(counts.values())
    return total if counts.keys() == expected and total <= 2**63 - 1 else None
