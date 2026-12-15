"""Пояснювана оцінка місця. Відстань, фото й уподобання не змінюють його рівня."""

from dataclasses import dataclass
from datetime import datetime, timezone
from math import log10
import re
from urllib.parse import urlsplit

from services.pageviews_service import needs_views


# Назва, бали за тип, орієнтир хвилин для дорослих та для родини.
TYPES = {
    "landmark": ("визначна пам’ятка", 22, 70, 55),
    "building": ("зовнішній огляд", 10, 25, 20),
    "palace": ("палац або історичний комплекс", 23, 90, 75),
    "monument": ("невеликий монумент", 5, 20, 15),
    "street": ("історична вулиця", 14, 45, 40),
    "district": ("історичний район", 19, 85, 65),
    "passage": ("торговий пасаж", 10, 40, 35),
    "cathedral": ("собор або базиліка", 21, 55, 45),
    "church": ("церква", 7, 40, 35),
    "museum": ("музей", 22, 105, 85),
    "large_museum": ("великий музей", 26, 165, 145),
    "small_museum": ("невеликий музей", 15, 70, 60),
    "park": ("парк або сад", 14, 65, 50),
    "viewpoint": ("оглядовий майданчик", 15, 45, 35),
    "amusement": ("тематичний парк", 26, 300, 270),
    "small_amusement": ("невеликий парк розваг", 12, 150, 130),
    "water_park": ("аквапарк", 20, 240, 210),
    "zoo": ("зоопарк або океанаріум", 19, 150, 130),
    "institution": ("установа", 0, 20, 20),
    "local_leisure": ("басейн, спортивний об’єкт або ферма", 0, 45, 40),
    "restaurant": ("заклад харчування", 4, 60, 60),
    "cinema": ("кінотеатр", 0, 25, 20),
    "performance": ("театр або концертний зал", 0, 30, 25),
    "hotel": ("готель", 0, 25, 20),
    "shop": ("магазин або ринок", 3, 35, 30),
    "nightlife": ("нічне життя", 5, 60, 60),
    "other": ("інше", 3, 45, 40),
}
TIER_NAMES = {1: "Обов’язково побачити", 2: "Варто відвідати", 3: "Приховані перлини", None: "Не визначено"}
REGIONAL_TYPES = {"amusement", "water_park", "zoo", "palace", "large_museum", "landmark"}
EVENT_TYPES = {"cinema", "performance"}
# Типи, які потрібно відсіяти раніше за оцінку: вони не є туристичними без окремих підтверджень.
NON_TOURIST_TYPES = {"institution", "local_leisure"}
# Родини сумісних типів потрібні, щоб не об’єднувати різні за змістом сутності.
TYPE_FAMILIES = (
    {"museum", "large_museum", "small_museum"},
    {"palace", "building", "landmark", "monument"},
    {"cathedral", "church"},
    {"amusement", "small_amusement", "water_park"},
    {"park"}, {"zoo"}, {"district", "street"},
)
# Типи, які вказує Wikidata Query Service через клас сутності.
WIKIDATA_TYPES = {
    "landmark": "landmark", "building": "building", "museum": "museum", "palace": "palace",
    "cathedral": "cathedral", "park": "park", "amusement": "amusement", "zoo": "zoo",
    "district": "district", "street": "street",
}
INSTITUTION_NAME = re.compile(
    r"\b(?:ehpad|maison de retraite|nursing home|retirement home|care home|h[oô]pital|hospital|clinique|clinic|"
    r"mairie|h[oô]tel de ville|town hall|city hall|assembl[ée]e|assembly|parliament|parlement|"
    r"s[ée]nat|senate|minist[èe]re|ministry|pr[ée]fecture|tribunal|[ée]cole|school|universit(?:y|é|ät)|"
    r"лікарня|будинок літніх|ратуша|мерія|міністерство|парламент|асамблея|школа|університет)\b", re.I)
# Адміністративні райони та транспортні вузли не є туристичними об’єктами самі по собі.
ADMIN_DISTRICT = re.compile(
    r"\b(?:arrondissement|bezirk|borough|округ|район міста|(?:\d+(?:st|nd|rd|th|ᵗʰ|er|e|ème)?|[ivxlc]+) (?:district|ward))\b",
    re.I)
TRANSPORT_HUB = re.compile(
    r"\b(?:(?:railway|train|bus|metro|subway|central) station|gare|bahnhof|stazione|estaci[óo]n|"
    r"вокзал|залізнична станція|автостанція|станція метро)\b", re.I)
UTILITY_NAME = re.compile(r"\b(?:lavatory|toilets?|public toilet|wc|туалет\w*|public restroom)\b", re.I)
HOTEL_BRAND = re.compile(
    r"\b(?:h[oô]tel(?! de ville| particulier| de)|hostel|resort hotel|hyatt|hilton|marriott|sheraton|radisson|"
    r"intercontinental|novotel|ibis|готель|хаят|хілтон|марріотт)\b", re.I)
INSTITUTION_TAGS = {
    "amenity": {"nursing_home", "hospital", "clinic", "doctors", "social_facility", "townhall",
                "courthouse", "police", "fire_station", "school", "kindergarten", "prison"},
    "office": {"government"},
}
RESIDENCE = re.compile(
    r"\b(?:(?:official|government|presidential|executive) (?:residence|palace)|residence of (?:the )?"
    r"(?:president|prime minister)|(?:урядов\w*|офіційн\w*|президентськ\w*) (?:резиденці\w*|палац\w*)|"
    r"резиденці\w* (?:президента|прем’єр-міністра|уряду)|résidence (?:officielle|présidentielle)|"
    r"palais présidentiel)\b", re.I)
GOVERNMENT_USE = re.compile(
    r"\b(?:senate|parliament|prime minister|government headquarters|s[ée]nat|parlement|premier ministre|"
    r"сенат\w*|парламент\w*|прем[’'ʼ-]?єр-міністр\w*|урядов\w+ резиденці\w*)\b", re.I)
GONE = re.compile(
    r"\b(?:demolished|destroyed|defunct|no longer exists|permanently closed|closed permanently|"
    r"зруйнован\w*|знесен\w*|знищен\w*|неіснуюч\w*|більше не існує|закрит\w* назавжди|"
    r"назавжди закрит\w*|démoli[e]?|détruit[e]?|fermé[e]? définitivement|"
    r"(?:former|closed|disused) (?:\w+ ){0,2}(?:theme|amusement|water) park|"
    r"колишн\w+ (?:\w+ ){0,2}парк (?:атракціонів|розваг)|ancien parc d['’]attractions|"
    r"(?:closed (?:in )?|закрит\w* (?:у |в )?|fermé en )(?:18|19|20)\d{2})\b", re.I)


def government_site(url):
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        return False
    return bool(set(host.lower().split(".")) & {"gov", "gouv", "gob", "senate", "senat", "parliament", "parlement"})

LOCAL_LEISURE_NAME = re.compile(
    r"\b(?:piscine|swimming|pool|basseins?|басейн|бассейн|stade|stadium|стадіон|gymnase|fitness|"
    r"sports? (?:centre|center|complex|hall)|complexe sportif|спортивн\w+|tennis|ferme|farm|ферма|"
    r"nautique|natatoire|aquatic)\b", re.I)
LOCAL_LEISURE_TAGS = {"swimming_pool", "sports_centre", "fitness_centre", "pitch", "stadium",
                      "sports_hall", "swimming_area", "track"}
WATER_PARK_NAME = re.compile(r"aqua ?(?:park|boulevard)|water ?park|аквапарк", re.I)
HINTS = {
    "amusement": r"amusement park|theme park|parc d[’']attractions|парк атракціонів|парк розваг",
    "water_park": r"water park|аквапарк",
    "zoo": r"zoological garden|zoo|aquarium|oceanarium|зоопарк|океанаріум",
    "cinema": r"cinéma|cinema|movie theat(?:er|re)|multiplex|кінотеатр|cineplex",
    "performance": r"concert (?:hall|venue)|salle de concert|cultural cent(?:re|er)|культурний центр|théâtre|theatre|theater|opera house|опера|концертн(?:а зала|ий зал)|театр",
    "passage": r"passage|galerie marchande|shopping arcade|торговий пасаж|пасаж",
    "large_museum": r"large museum|major museum|великий музей",
    "small_museum": r"small museum|house museum|невеликий музей|будинок-музей",
    "museum": r"museum|musée|museo|музей|музеї|art gallery|художня галерея",
    "restaurant": r"restaurant|café|bistro|brasserie|кафе|ресторан|кав’ярня|піцерія",
    "shop": r"souvenirs?|gift shop|shopping mall|department store|сувеніри|магазин",
    "viewpoint": r"viewpoint|observation deck|оглядовий майданчик",
    "palace": r"palace|palais|castle|château|citadel|палац|фортеця|замок|історичний комплекс",
    "cathedral": r"cathedral|cathédrale|basilica|basilique|собор|базиліка",
    "church": r"church|église|chapel|церква|каплиця",
    "monument": r"monument|statue|bust|memorial|пам[’']ятник|монумент|статуя|погруддя",
    "district": r"historic (?:district|quarter)|old town|історичний район|старе місто",
    "street": r"avenue|boulevard|historic street|вулиця|проспект|бульвар",
    "park": r"park|parc|jardin|garden|парк|сад|сквер",
    "landmark": r"landmark|tower|triumphal arch|triumphal gate|вежа|арка|тріумфальні ворота",
}
HINTS = {kind: re.compile(r"\b(?:" + pattern + r")\b", re.I) for kind, pattern in HINTS.items()}
OSM_TYPES = {
    "theme_park": "amusement", "water_park": "water_park", "zoo": "zoo", "aquarium": "zoo",
    "cinema": "cinema", "theatre": "performance", "concert_hall": "performance",
    "cathedral": "cathedral", "basilica": "cathedral", "church": "church", "chapel": "church",
    "palace": "palace", "castle": "palace", "fort": "palace", "manor": "palace",
    "museum": "museum", "gallery": "museum", "viewpoint": "viewpoint", "park": "park",
    "garden": "park", "memorial": "monument", "monument": "monument", "tower": "landmark",
    "restaurant": "restaurant", "cafe": "restaurant", "nightclub": "nightlife",
}


def fields(place):
    return place if isinstance(place, dict) else vars(place)


def place_type(place):
    row = fields(place)
    meta = row.get("tourism_metadata") or {}
    tags = meta.get("tags", {})
    keys = meta.get("categories", [])
    categories = set(row.get("category_ids", row.get("categories", ())))
    name = row.get("name") or ""
    description = (row.get("description") or "")[:240]
    # Сайт установи враховуємо для палаців, а не для всіх муніципальних музеїв або парків.
    palace = (meta.get("wd_type") == "palace" or tags.get("building") == "palace"
              or HINTS["palace"].search(name) or HINTS["palace"].search(description))
    if (meta.get("official_residence") or tags.get("government") == "residence"
            or (palace and (meta.get("government_use") or government_site(row.get("website_url"))
                            or GOVERNMENT_USE.search(description)))
            or RESIDENCE.search(name) or RESIDENCE.search(description)):
        return "institution"
    if (tags.get("tourism") in {"hotel", "hostel", "motel", "guest_house"}
            or "accommodation.hotel" in keys or tags.get("building") == "hotel"
            or re.search(r"\b(?:h[oô]tel(?! de ville| particulier)|готель|hostel)\b", name, re.I)
            or (meta.get("wd_type") in {"landmark", "building"} and not meta.get("heritage")
                and any(HOTEL_BRAND.search(alias) for alias in (name, *meta.get("alt_names", ()))))):
        return "hotel"
    # Лікарні, будинки для літніх людей і звичайні адміністрації не є палацами, навіть якщо назва містить «château».
    if (any(tags.get(key) in values for key, values in INSTITUTION_TAGS.items())
            or INSTITUTION_NAME.search(name)):
        return "institution"
    wikidata_type = WIKIDATA_TYPES.get(meta.get("wd_type"))
    if wikidata_type is None and not WATER_PARK_NAME.search(name) and (
            tags.get("leisure") in LOCAL_LEISURE_TAGS or LOCAL_LEISURE_NAME.search(name)):
        return "local_leisure"
    if wikidata_type:
        return wikidata_type
    if (tags.get("tunnel") == "building_passage" or HINTS["passage"].search(name)
            or (7 in categories and re.search(r"\b(?:galerie|gallery|галерея)\b", name, re.I))):
        return "passage"
    if ("entertainment.cinema" in keys or tags.get("amenity") == "cinema"):
        return "cinema"
    if (tags.get("amenity") in ("theatre", "concert_hall", "arts_centre")
            or any(k.endswith((".theatre", ".concert_hall", ".arts_centre")) for k in keys)):
        return "performance"
    if HINTS["cathedral"].search(description) or HINTS["cathedral"].search(name):
        return "cathedral"
    for key in ("tourism", "leisure", "amenity", "castle_type", "building", "historic"):
        value = tags.get(key)
        if value in OSM_TYPES:
            return OSM_TYPES[value]
    for key in sorted(keys, key=lambda value: (-value.count("."), value)):
        kind = OSM_TYPES.get(key.rsplit(".", 1)[-1])
        if kind:
            return kind
    for text in (description, name):
        for kind, pattern in HINTS.items():
            if pattern.search(text):
                return kind
    if tags.get("place") in ("quarter", "neighbourhood", "suburb"):
        return "district"
    if tags.get("highway") in ("pedestrian", "living_street") and categories & {1, 2}:
        return "street"
    if "tourism.sights.building" in keys:
        return "building"
    for category, kind in ((11, "nightlife"), (5, "restaurant"), (7, "shop"), (9, "viewpoint"), (4, "park")):
        if category in categories:
            return kind
    return "landmark" if categories & {1, 2} else "other"


@dataclass(frozen=True)
class Assessment:
    kind: str
    tier: int | None
    score: float
    confidence: str
    parts: dict
    reason: str
    views: int | None


def assess(place, now=None):
    row = fields(place)
    meta = row.get("tourism_metadata") or {}
    kind = place_type(place)
    qid, article = bool(row.get("wikidata_id")), bool(row.get("wikipedia"))
    # Кількість мовних версій з wbgetentities точніша; sitelinks із WDQS — тимчасовий сигнал.
    languages = meta.get("languages", meta.get("sitelinks", 0))
    heritage = bool(meta.get("heritage"))
    importance = meta.get("importance", 0)
    views = row.get("popularity_views")
    stamp = row.get("popularity_updated_at")
    if ((stamp and needs_views(stamp, now or datetime.now(timezone.utc)))
            or (not stamp and (row.get("source") or row.get("discovery_source")))):
        views = None
    rejected = ""
    institutional = False
    if kind == "institution":
        # Популярність установи не означає туристичної цінності її будівлі.
        if heritage or importance >= 3:
            kind, institutional, views = "building", True, None
        else:
            rejected = "звичайна установа без підтвердженої цінності будівлі"
    if kind in {"amusement", "water_park", "local_leisure"}:
        known_big = languages >= 10 or (views is not None and views >= 20000) or importance >= 3
        if kind == "amusement" and not known_big:
            kind = "small_amusement"
        elif kind == "water_park" and not (qid or article or languages):
            kind = "local_leisure"
        elif kind == "local_leisure" and (heritage or importance >= 3 or languages >= 15) and qid:
            kind = "building"
    strong = (languages >= 30 or (views is not None and views >= 50000) or importance >= 3
              or (kind == "amusement" and languages >= 20))
    evidence = bool(article or languages or views is not None or heritage or importance >= 2)
    identified = bool(qid or evidence or row.get("description"))
    notable = heritage or importance >= 3 or languages >= 15
    venue = kind in EVENT_TYPES
    if kind in EVENT_TYPES | {"hotel"}:
        if notable and (article or languages or strong) and (heritage or importance >= 3):
            kind = "building"
        else:
            rejected = "немає підтвердженої цінності зовнішнього огляду"
    if kind == "museum":
        if meta.get("scale") == "small" or HINTS["small_museum"].search(row.get("description") or ""):
            kind = "small_museum"
        elif meta.get("scale") == "large" or languages >= 35 or (strong and notable):
            kind = "large_museum"
    if kind == "monument" and strong and notable:
        kind = "landmark"
    name = row.get("name") or ""
    if not name.strip() or meta.get("access") in ("private", "no"):
        rejected = "немає назви або доступ заборонений"
    elif kind == "district" and not meta.get("heritage") and any(
            ADMIN_DISTRICT.search(alias) for alias in (name, *meta.get("alt_names", ()))):
        rejected = "адміністративний район без підтвердження історичного кварталу"
    elif UTILITY_NAME.search(name):
        rejected = "громадська споруда без туристичної цінності"
    elif (kind in {"building", "landmark", "other"} and meta.get("tags", {}).get("tourism") not in {"attraction", "museum"}
          and any(TRANSPORT_HUB.search(alias) for alias in (name, *meta.get("alt_names", ())))):
        rejected = "транспортний вузол без підтвердженої туристичної цінності"
    elif kind in {"monument", "church", "building", "shop", "street", "district", "passage"} and not evidence:
        rejected = "недостатньо ознак туристичної цінності"
    elif kind == "park" and not identified and not HINTS["park"].search(name):
        rejected = "немає підтвердження типу парку"
    elif kind == "park" and re.search(r"\b(?:square|сквер|pocket park)\b", name, re.I) and not notable and not strong:
        rejected = "локальний сквер без ознак значущості"
    elif kind == "other" and not identified:
        rejected = "невизначений тип без додаткових даних"
    elif kind == "landmark" and not evidence and not HINTS["landmark"].search(name):
        rejected = "лише загальна категорія пам’ятки"
    if kind == "other" and not (heritage or strong or views is not None):
        rejected = "відсутня конкретна туристична ознака"
    if kind == "shop" and not notable:
        rejected = "звичайний магазин"
    if kind == "local_leisure":
        rejected = "басейн, спортивний об’єкт або ферма без ознак туристичної цінності"
    if kind == "small_amusement" and not identified:
        rejected = "немає підтвердження парку розваг"
    tags = meta.get("tags", {})
    if (kind == "small_amusement" and meta.get("wd_type") == "amusement"
            and not (row.get("website_url") or row.get("opening_hours") or tags.get("tourism") == "theme_park")):
        rejected = "немає ознак роботи невеликого парку, потрібна перевірка"
    if (meta.get("ended") or tags.get("building") in {"demolished", "destroyed", "razed"}
            or any(tags.get(key) == "yes" for key in ("demolished", "destroyed", "razed", "permanently_closed",
                                                      "abandoned", "disused"))
            or any(GONE.search(alias) for alias in meta.get("alt_names", ()))
            or GONE.search(name) or GONE.search(row.get("description") or "")):
        rejected = "об’єкт припинив існування або закритий назавжди"
    parts = {
        "тип": TYPES[kind][1],
        "ідентифікація": 2 * qid + 4 * article + 2 * bool(row.get("description")),
        "мови": min(20, round(11 * log10(1 + languages), 2)),
        "спадщина": 8 * heritage + 3 * importance,
        "масштаб": 4 * bool(meta.get("notable_visits")),
        "перегляди": round(min(32, 8 * log10(1 + views / 10)), 2) if views is not None else 4,
    }
    score = round(min(100, sum(parts.values())), 2)
    confidence = "висока" if (qid and article and (languages or views is not None)) else "середня" if evidence else "низька"
    # Для типів з малою власною значущістю самих Pageviews недостатньо для Tier 1.
    independent = (languages >= 15 or heritage or importance >= 2
                   or kind not in {"park", "street", "district", "building"})
    major = kind in REGIONAL_TYPES | {"cathedral", "museum", "district", "park", "street", "building"}
    if rejected:
        tier = None
    elif strong and score >= 48 and major and independent:
        # Pageviews самі по собі не роблять місце головним: потрібен ще незалежний сигнал.
        tier = 1
    elif kind in {"restaurant", "shop", "nightlife"}:
        tier = 3
    elif score >= 28 and evidence:
        tier = 2
    elif kind in {"other", "church", "monument", "building"} and score < 10:
        tier = None
        rejected = "замало підтверджених сигналів"
    else:
        tier = 3
    if (institutional or venue and languages < 60) and tier == 1:
        # Будівля діючої установи може бути цікавою, але не головним символом лише через популярність установи.
        tier = 2
    return Assessment(kind, tier, score, confidence, parts, rejected or TIER_NAMES[tier], views)


def same_family(first, second):
    return first == second or any(first in family and second in family for family in TYPE_FAMILIES)


def enrichment_potential(place, interests=()):
    """Оцінка потреби дозбирати метадані. Не залежить від результату assess, щоб уникнути замкненого кола:
    місце без метаданих не повинно губитися в черзі лише через низьку оцінку."""
    row = fields(place)
    meta = row.get("tourism_metadata") or {}
    kind = place_type(place)
    score = 0.0
    if row.get("wikidata_id"):
        score += 10
    known = meta.get("languages", meta.get("sitelinks"))
    if known is None:
        # Невідома кількість мовних версій не дорівнює нулю: QID із порожніми метаданими перевіряємо першими.
        score += 20 if row.get("wikidata_id") else 0
    else:
        score += min(20, 10 * log10(1 + known))
    score += 6 * bool(meta.get("heritage")) + 2 * min(3, meta.get("importance", 0))
    if kind in NON_TOURIST_TYPES | {"restaurant", "shop", "hotel", "cinema", "performance", "nightlife", "other"}:
        score -= 20
    elif kind in TYPES and TYPES[kind][1] >= 14:
        score += 6
    if set(row.get("categories") or ()) & set(interests):
        score += 4
    # Невідома популярність не прирівнюється до нульової: ніколи не перевірене місце отримує бонус.
    if row.get("pageviews_checked_at") is None:
        score += 8
    return score
