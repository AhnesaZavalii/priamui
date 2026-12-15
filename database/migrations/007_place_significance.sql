BEGIN;

-- Зберігаємо походження сигналів окремо від розрахованого рівня.
ALTER TABLE public.places
    ADD COLUMN tourist_type varchar(32),
    ADD COLUMN significance_score numeric(5,2) CHECK (significance_score BETWEEN 0 AND 100),
    ADD COLUMN significance_tier smallint CHECK (significance_tier BETWEEN 1 AND 3),
    ADD COLUMN assessed_at timestamptz,
    ADD COLUMN tourism_metadata jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(tourism_metadata) = 'object'),
    ADD COLUMN wikidata_checked_at timestamptz,
    ADD COLUMN pageviews_checked_at timestamptz,
    ADD COLUMN photo_checked_at timestamptz;

-- Справжнє місто залишається в places.city_id. Тут лише підтверджені зв’язки для виїздів.
CREATE TABLE public.nearby_places (
    destination_id integer NOT NULL REFERENCES public.cities(id) ON DELETE CASCADE,
    place_id integer NOT NULL REFERENCES public.places(id) ON DELETE CASCADE,
    distance_m integer NOT NULL CHECK (distance_m BETWEEN 0 AND 50000),
    verified_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (destination_id, place_id)
);
CREATE INDEX nearby_places_place_idx ON public.nearby_places(place_id);

-- Свіжість пошуку не залежить від часу останньої спроби отримати фото або статистику.
CREATE TABLE public.place_search_cache (
    city_id integer PRIMARY KEY REFERENCES public.cities(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    radius_m integer NOT NULL CHECK (radius_m BETWEEN 100 AND 20000),
    nearby_radius_m integer NOT NULL CHECK (nearby_radius_m BETWEEN 0 AND 50000),
    searched_at timestamptz NOT NULL
);

COMMIT;
