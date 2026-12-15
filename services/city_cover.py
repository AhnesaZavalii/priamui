"""Обкладинка подорожі: головне зображення статті міста у Вікіпедії з перевіркою ліцензії на Commons."""

from __future__ import annotations

from services.place_service import distance_metres
from services.tourism_http import SourceError
from services.wikidata_service import ImageDiagnostics, fetch_images, file_name, object_dict
from services.wikipedia_service import api_url


# Стаття з однаковою назвою може стосуватися іншого міста, тому координати статті мають збігатися з містом.
MAX_DISTANCE_KM = 30


def article_image(http, city):
    """Назва файлу головного зображення статті, координати якої збігаються з містом. None, якщо такої немає."""
    titles = list(dict.fromkeys(name for name in (city.get("international_name"), city.get("name")) if name))
    if not titles:
        return None
    data = http.json("POST", api_url("en"), data={
        "action": "query", "prop": "pageimages|coordinates", "piprop": "name", "colimit": "max",
        "redirects": 1, "titles": "|".join(titles), "format": "json", "formatversion": 2,
    })
    pages = object_dict(data.get("query")).get("pages")
    if not isinstance(pages, list):
        raise SourceError("Wikipedia не повернула список статей.")
    here = type("Point", (), {"latitude": city["latitude"], "longitude": city["longitude"]})
    for page in pages:
        page = object_dict(page)
        name = file_name(page.get("pageimage"))
        for point in page.get("coordinates") or ():
            point = object_dict(point)
            if (name and isinstance(point.get("lat"), (int, float)) and isinstance(point.get("lon"), (int, float))
                    and distance_metres(here, type("Point", (), {"latitude": point["lat"], "longitude": point["lon"]}))
                    <= MAX_DISTANCE_KM * 1000):
                return name
    return None


def fetch_cover(http, city):
    """{image_url, image_license, image_attribution} або None. Помилки джерел не переривають планування."""
    try:
        name = article_image(http, city)
        photo = fetch_images(http, [name], ImageDiagnostics()).get(name) if name else None
    except (SourceError, ValueError):
        return None
    return dict(photo) if photo else None
