import os
from dotenv import load_dotenv

load_dotenv()

class Config:

    SECRET_KEY = os.getenv("SECRET_KEY")
    DEBUG = os.getenv("FLASK_DEBUG", "false").strip().lower() in ("1", "true", "yes")

    DB_HOST = os.getenv("DB_HOST")
    DB_PORT = os.getenv("DB_PORT")
    DB_NAME = os.getenv("DB_NAME")
    DB_USER = os.getenv("DB_USER")
    DB_PASSWORD = os.getenv("DB_PASSWORD")

    GEOAPIFY_API_KEY = os.getenv("GEOAPIFY_API_KEY")
    SERPAPI_API_KEY = os.getenv("SERPAPI_API_KEY")
    APISH_API_KEY = os.getenv("APISH_API_KEY")
    PRIAMUI_API_CONTACT = os.getenv("PRIAMUI_API_CONTACT")
    # Додатковий пошук значущих місць через Wikidata Query Service. "0" вимикає його.
    PRIAMUI_WIKIDATA_DISCOVERY = os.getenv("PRIAMUI_WIKIDATA_DISCOVERY", "1")

    MAIL_SERVER = os.getenv("MAIL_SERVER")
    MAIL_PORT = int(os.getenv("MAIL_PORT", 587))
    MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "True").lower() == "true"

    MAIL_USERNAME = os.getenv("MAIL_USERNAME")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")

    MAIL_DEFAULT_SENDER = (
        "Priamui",
        os.getenv("MAIL_DEFAULT_SENDER")
    )

    APP_URL = os.getenv("APP_URL", "http://127.0.0.1:5000")
