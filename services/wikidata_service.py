from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
import re
from unicodedata import normalize
from urllib.parse import urlsplit

from services.overpass_service import qid, wikipedia_url
from services.place_quality import GONE, GOVERNMENT_USE, RESIDENCE
from services.tourism_http import SourceError, clean_text, web_url


WIKIDATA = "https://www.wikidata.org/w/api.php"
COMMONS = "https://commons.wikimedia.org/w/api.php"
BATCH_SIZE = 50
MAX_IMAGE_OPTIONS = 3
COMMONS_THUMB_HOSTS = {"upload.wikimedia.org", "thumb.wikimedia.org"}


@dataclass
class ImageDiagnostics:
    requested: set[str] = field(default_factory=set)
    received: set[str] = field(default_factory=set)
    accepted: set[str] = field(default_factory=set)
    rejected: dict[str, str] = field(default_factory=dict)


def object_dict(value):
    return value if isinstance(value, dict) else {}


def localized(entity, field, limit, languages=("uk", "en")):
    translations = object_dict(entity.get(field))
    for language in languages:
        value = clean_text(object_dict(translations.get(language)).get("value"), limit)
        if value:
            return value
    return None


def claim_values(entity, property_id):
    claims = object_dict(entity.get("claims")).get(property_id)
    if not isinstance(claims, list):
        return
    records = [record for record in claims if isinstance(record, dict)
               and record.get("rank") != "deprecated"]
    records.sort(key=lambda record: record.get("rank") != "preferred")
    for record in records:
        snak = object_dict(record.get("mainsnak"))
        if snak.get("snaktype") == "value":
            yield object_dict(snak.get("datavalue")).get("value")


def file_name(value):
    if not isinstance(value, str):
        return None
    normalized = normalize("NFC", value.replace("_", " "))
    if normalized[:5].lower() == "file:":
        normalized = normalized[5:]
    value = clean_text(normalized, 255)
    return value if value and not any(char in value for char in "|#<>[]{}") else None


def image_options(entity):
    result = []
    for value in claim_values(entity, "P18"):
        name = file_name(value)
        if name and name not in result:
            result.append(name)
            if len(result) == MAX_IMAGE_OPTIONS:
                break
    return tuple(result)


def parse_entity(entity, *, include_languages=False):
    sitelinks = object_dict(entity.get("sitelinks"))
    wikipedia = None
    articles = {key[:-4]: link["title"] for key, link in sitelinks.items()
                if re.fullmatch(r"[a-z]{2,3}(?:_[a-z0-9]+)*wiki", key)
                and clean_text(object_dict(link).get("title"), 500)}
    for language in dict.fromkeys(("en", "uk", *sorted(articles))):
        wikipedia = wikipedia_url(language.replace("_", "-"), articles.get(language))
        if wikipedia:
            break
    files = image_options(entity)
    ukrainian = localized(entity, "descriptions", 1000, ("uk",))
    english = localized(entity, "descriptions", 1000, ("en",))
    # Перевіряємо завершення існування самої сутності, а не, наприклад, строк повноважень її директора.
    today = datetime.now(timezone.utc).date().isoformat()
    ended = any(
        isinstance(stamp, str) and re.fullmatch(r"\+\d{4}-\d{2}-\d{2}T.*", stamp) and stamp[1:11] <= today
        for prop in ("P576", "P3999", "P582") for value in claim_values(entity, prop)
        for stamp in [object_dict(value).get("time")]
    )
    descriptions = [text for text in (ukrainian, english) if text]
    ended = ended or any(GONE.search(text) for text in descriptions)
    residence = (any(object_dict(value).get("id") == "Q481289"
                     for prop in ("P31", "P366") for value in claim_values(entity, prop))
                 or any(RESIDENCE.search(text) for text in descriptions))
    # Зв’язки комплексу вже є у claims. Окремий запит до Wikidata не потрібен.
    relations = {}
    for prop, key in (("P361", "part_of"), ("P527", "has_parts")):
        ids = {qid(object_dict(value).get("id")) for value in claim_values(entity, prop)} - {None}
        if ids:
            relations[key] = sorted(ids)
    return {
        **relations,
        **({"ended": True} if ended else {}),
        **({"official_residence": True} if residence else {}),
        **({"government_use": True} if any(GOVERNMENT_USE.search(t) for t in descriptions) else {}),
        **({"languages": len(articles)} if include_languages else {}),
        "name": localized(entity, "labels", 255),
        "name_uk": localized(entity, "labels", 255, ("uk",)),
        "description": ukrainian or english,
        "description_language": "uk" if ukrainian else "en" if english else None,
        "website_url": next(filter(None, map(web_url, claim_values(entity, "P856"))), None),
        "wikipedia": wikipedia,
        "files": files,
    }


def fetch_entities(http, ids, *, include_languages=False):
    ids = list(dict.fromkeys(filter(qid, ids)))
    if not ids:
        return {}
    if len(ids) > BATCH_SIZE:
        raise ValueError("Обмеження Wikidata — 50 ID на запит.")
    data = http.json("GET", WIKIDATA, params={
        "action": "wbgetentities", "ids": "|".join(ids),
        "props": "labels|descriptions|claims|sitelinks", "languages": "uk|en",
        "format": "json",
    })
    entities = data.get("entities")
    if not isinstance(entities, dict):
        raise SourceError("Wikidata не повернула словник entities.")
    return {identifier: parse_entity(entity, include_languages=include_languages) for identifier in ids
            if (entity := object_dict(entities.get(identifier))) and "missing" not in entity}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def metadata_value(metadata, key):
    entry = metadata.get(key)
    value = entry.get("value") if isinstance(entry, dict) else entry
    if isinstance(value, dict):
        value = value.get("en") or value.get("uk")
    return clean_text(value, 4096)


def has_restrictions(metadata):
    entry = metadata.get("Restrictions")
    if isinstance(entry, dict) and "value" in entry:
        entry = entry["value"]
    return bool(entry.strip() if isinstance(entry, str) else entry)


def approved_license(title, url):
    url = web_url(url, {"creativecommons.org"})
    if not title or not url:
        return None
    match = re.fullmatch(r"CC (BY-SA|BY) (2\.0|2\.5|3\.0|4\.0)", title, re.IGNORECASE)
    if match:
        path = f"/licenses/{match[1].lower()}/{match[2]}"
    elif title.upper() in ("CC0", "CC0 1.0"):
        path = "/publicdomain/zero/1.0"
    else:
        return None
    parts = urlsplit(url)
    if (parts.query or parts.fragment or parts.username is not None
            or parts.netloc.lower() != "creativecommons.org"
            or not re.fullmatch(re.escape(path) + r"(?:/(?:deed|legalcode)(?:\.[a-zA-Z0-9-]{1,16})?)?/?",
                                parts.path)):
        return None
    return f"https://creativecommons.org{path}/"


def author_text(value):
    if not value:
        return None
    parser = PlainText()
    parser.feed(value)
    author = clean_text("".join(parser.parts), 1000)
    if not author or author.casefold() in ("unknown", "unknown author", "невідомий", "?"):
        return None
    return author


def https_image_url(value, hosts):
    url = web_url(value, hosts)
    if url and url.startswith("https://") and urlsplit(url).netloc.lower() in hosts:
        return url
    return None


def image_details(page):
    records = page.get("imageinfo")
    if not isinstance(records, list) or not records:
        return None, "відсутній файл або imageinfo"
    info = object_dict(records[0])
    meta = object_dict(info.get("extmetadata"))
    if has_restrictions(meta):
        return None, "Commons позначив обмеження використання"
    if info.get("mime") not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return None, "непідтримуваний формат зображення"
    source = https_image_url(info.get("descriptionurl"), {"commons.wikimedia.org"})
    image = (https_image_url(info.get("thumburl"), COMMONS_THUMB_HOSTS)
             or https_image_url(info.get("url"), {"upload.wikimedia.org"}))
    if not source or not image:
        return None, "непідтверджена URL-адреса Commons або зображення"
    title = metadata_value(meta, "LicenseShortName")
    link = metadata_value(meta, "LicenseUrl")
    if not title or not link:
        return None, "Commons не вказав назву або URL ліцензії"
    license_url = approved_license(title, link)
    if not license_url:
        return None, "ліцензія або її офіційний URL не підтверджені"
    author = (author_text(metadata_value(meta, "Attribution"))
              or author_text(metadata_value(meta, "Artist")))
    if not author:
        return None, "автора не встановлено"
    return {
        "image_url": image, "image_license": title,
        "image_attribution": f"{author} · {source} · {license_url}",
    }, None


def parse_image(page):
    return image_details(page)[0]


def fetch_images(http, filenames, diagnostics=None):
    names = list(dict.fromkeys(filter(None, map(file_name, filenames))))
    if not names:
        return {}
    if len(names) > BATCH_SIZE:
        raise ValueError("Обмеження Commons — 50 файлів на запит.")
    titles = ["File:" + name for name in names]
    if diagnostics is not None:
        diagnostics.requested.update(names)
    data = http.json("POST", COMMONS, data={
        "action": "query", "prop": "imageinfo", "titles": "|".join(titles),
        "iiprop": "url|mime|extmetadata", "iiurlwidth": 640, "redirects": 1,
        "iiextmetadatafilter": "Artist|Attribution|LicenseShortName|LicenseUrl|Restrictions",
        "format": "json", "formatversion": 2,
    })
    query = object_dict(data.get("query"))
    pages = query.get("pages")
    if not isinstance(pages, list):
        raise SourceError("Commons не повернула список сторінок файлів.")
    images = {file_name(page.get("title")): image_details(page) for page in pages
              if isinstance(page, dict) and file_name(page.get("title"))}
    aliases = {}
    for key in ("normalized", "redirects"):
        entries = query.get(key)
        if isinstance(entries, list):
            for entry in entries:
                if (isinstance(entry, dict) and isinstance(entry.get("from"), str)
                        and isinstance(entry.get("to"), str)):
                    origin, target = file_name(entry["from"]), file_name(entry["to"])
                    if origin and target and origin != target:
                        aliases[origin] = target
    result = {}
    for name in names:
        title = name
        seen = set()
        while title in aliases and title not in seen:
            seen.add(title)
            title = aliases[title]
        photo, reason = images.get(title, (None, "файл відсутній у відповіді Commons"))
        if diagnostics is not None:
            if title in images and reason != "відсутній файл або imageinfo":
                diagnostics.received.add(name)
            if photo:
                diagnostics.accepted.add(name)
            else:
                diagnostics.rejected[name] = reason
        if photo:
            result[name] = photo
    return result
