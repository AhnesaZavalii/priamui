"""Короткі описи та головні зображення місць із Вікіпедії (безкоштовний MediaWiki API без ключа).

Для статті англійською беремо її вступ, зображення та посилання на українську статтю, а потім вступ
українською. Текст Вікіпедії поширюється за CC BY-SA, тому разом з описом зберігаємо посилання на статтю.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from services.tourism_http import SourceError, clean_text
from services.wikidata_service import file_name, object_dict


BATCH_SIZE = 20
SENTENCES = 3
SUMMARY_LIMIT = 320
CYRILLIC = re.compile(r"[а-яіїєґ]", re.IGNORECASE)
PARENTHESES = re.compile(r"\s*[(（][^()（）]*[)）]")


def api_url(language):
    return f"https://{language}.wikipedia.org/w/api.php"


def article_url(language, title):
    return f"https://{language}.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='')}"


def tidy_summary(text, limit=SUMMARY_LIMIT):
    """Прибирає дужки (транскрипції, іноземні назви) і обрізає текст за межею речення."""
    text = clean_text(PARENTHESES.sub("", text or ""), 4000)
    if not text or not CYRILLIC.search(text):
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # Остання крапка, після якої йде пробіл: так не обриваємо речення посередині, а скорочення на кшталт «св.» малоймовірні.
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit // 2:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:") + "…"


def fetch_pages(http, language, titles, *, links=False):
    """Повертає {назва із запиту: {"title", "extract", "image", "uk_title"}} для знайдених статей."""
    titles = list(dict.fromkeys(titles))
    if not titles:
        return {}
    if len(titles) > BATCH_SIZE:
        raise ValueError("Обмеження MediaWiki для витягів — 20 статей на запит.")
    params = {
        "action": "query", "prop": "extracts|pageimages" + ("|langlinks" if links else ""),
        "exintro": 1, "explaintext": 1, "exsentences": SENTENCES, "exlimit": "max",
        "piprop": "name", "redirects": 1, "titles": "|".join(titles), "format": "json", "formatversion": 2,
    }
    if links:
        params.update(lllang="uk", lllimit="max")
    data = http.json("POST", api_url(language), data=params)
    query = object_dict(data.get("query"))
    pages = query.get("pages")
    if not isinstance(pages, list):
        raise SourceError("Wikipedia не повернула список статей.")
    found = {}
    for page in pages:
        page = object_dict(page)
        title = clean_text(page.get("title"), 255)
        if not title or page.get("missing"):
            continue
        translations = [object_dict(item) for item in page.get("langlinks") or [] if isinstance(item, dict)]
        found[title] = {
            "title": title,
            "extract": clean_text(page.get("extract"), 4000),
            "image": file_name(page.get("pageimage")),
            "uk_title": next((clean_text(item.get("title"), 255) for item in translations
                              if item.get("lang") == "uk"), None),
        }
    aliases = {}
    for key in ("normalized", "redirects"):
        for entry in query.get(key) or ():
            entry = object_dict(entry)
            if isinstance(entry.get("from"), str) and isinstance(entry.get("to"), str):
                aliases[entry["from"]] = entry["to"]
    result = {}
    for title in titles:
        target, seen = title, set()
        while target in aliases and target not in seen:
            seen.add(target)
            target = aliases[target]
        if target in found:
            result[title] = found[target]
    return result
