"""Картки подорожей для сторінки «Мої подорожі»: підписи, стан плану й фото з готового маршруту."""

from services.result_page import plural
from services.wikidata_service import COMMONS_THUMB_HOSTS, https_image_url


def photo_of(row):
    """Обкладинка міста, інакше фото першої пам'ятки маршруту. Лише зображення з підтвердженою ліцензією."""
    cover = row["cover"] or {}
    url = https_image_url(cover.get("image_url"), COMMONS_THUMB_HOSTS)
    if url:
        return url, f"{cover.get('image_license', '')} · {cover.get('image_attribution', '')}".strip(" ·")
    visit = row["visit_photo"] or {}
    url = https_image_url(visit.get("image_url"), COMMONS_THUMB_HOSTS)
    if url and visit.get("image_license") and visit.get("image_attribution"):
        return url, f"{visit['image_license']} · {visit['image_attribution']}"
    return None, ""


def status_of(row, today):
    """(підпис, чи потребує уваги). Стан плану важливіший за дати, коли маршрут не готовий."""
    if row["status"] in ("pending", "running"):
        return "Маршрут формується", False
    if row["status"] == "failed" and not row["saved_at"]:
        return "Маршрут не сформовано", True
    if row["result_status"] == "partial":
        return "Потребує уточнення", True
    if not row["saved_at"]:
        return "Без маршруту", True
    if row["end_date"] < today:
        return "Завершено", False
    if row["start_date"] <= today:
        return "Зараз у подорожі", False
    return "Попереду", False


def build_cards(rows, today):
    cards = []
    for row in rows:
        photo, credit = photo_of(row)
        label, attention = status_of(row, today)
        cards.append({
            "id": row["id"], "city": row["city_name"], "country": row["country_name"],
            "dates": f"{row['start_date']:%d.%m.%Y} — {row['end_date']:%d.%m.%Y}",
            "duration": plural(row["days"], "день", "дні", "днів"),
            "travelers": plural(row["travelers"], "турист", "туристи", "туристів"),
            "photo": photo, "credit": credit, "status": label, "attention": attention,
        })
    return cards
