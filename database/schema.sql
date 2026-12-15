-- Схема Priamui для нової бази PostgreSQL.
BEGIN;
SET LOCAL standard_conforming_strings = on;
CREATE SCHEMA IF NOT EXISTS public;

CREATE TABLE public.users (
    id integer GENERATED ALWAYS AS IDENTITY,
    name character varying(100) NOT NULL,
    email character varying(255) NOT NULL,
    password_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    is_verified BOOLEAN NOT NULL DEFAULT FALSE,
    verified_at TIMESTAMPTZ,
    verification_sent_at TIMESTAMPTZ,
    password_reset_sent_at TIMESTAMPTZ,
    password_changed_at TIMESTAMPTZ
);

CREATE TABLE public.countries (
    id integer GENERATED ALWAYS AS IDENTITY,
    name character varying(100) NOT NULL,
    code character varying(2) NOT NULL
);

CREATE TABLE public.cities (
    id integer GENERATED ALWAYS AS IDENTITY,
    country_id integer NOT NULL,
    name character varying(150) NOT NULL,
    latitude double precision,
    longitude double precision,
    international_name character varying(150),
    geonames_id bigint,
    CONSTRAINT cities_geonames_id_positive CHECK (geonames_id > 0),
    CONSTRAINT cities_geonames_id_key UNIQUE (geonames_id)
);

CREATE TABLE public.categories (
    id integer GENERATED ALWAYS AS IDENTITY,
    name character varying(100) NOT NULL,
    description text
);

CREATE TABLE public.places (
    id integer GENERATED ALWAYS AS IDENTITY,
    city_id integer NOT NULL,
    name character varying(255) NOT NULL,
    description text,
    address text,
    latitude double precision,
    longitude double precision,
    estimated_price numeric(10,2),
    currency character varying(3),
    image_url text,
    website_url text,
    source character varying(50),
    external_id character varying(100),
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    osm_type character varying(10),
    opening_hours text,
    fee text,
    wikidata_id character varying(30),
    wikipedia text,
    popularity_views bigint,
    popularity_updated_at timestamp with time zone,
    booking_url text,
    image_license text,
    image_attribution text,
    CONSTRAINT places_estimated_price_check CHECK ((estimated_price >= (0)::numeric)),
    CONSTRAINT places_popularity_views_check CHECK ((popularity_views >= 0))
);

CREATE TABLE public.place_categories (
    place_id integer NOT NULL,
    category_id integer NOT NULL
);

CREATE TABLE public.trips (
    id integer GENERATED ALWAYS AS IDENTITY,
    user_id integer NOT NULL,
    city_id integer NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    budget numeric(12,2) NOT NULL,
    currency character varying(3) NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT trips_budget_check CHECK ((budget > (0)::numeric)),
    CONSTRAINT trips_check CHECK ((end_date >= start_date))
);

CREATE TABLE public.travelers (
    id integer GENERATED ALWAYS AS IDENTITY,
    trip_id integer NOT NULL,
    traveler_type character varying(10) NOT NULL,
    age integer,
    CONSTRAINT travelers_check CHECK (((((traveler_type)::text = 'adult'::text) AND (age IS NULL)) OR (((traveler_type)::text = 'child'::text) AND (age IS NOT NULL) AND ((age >= 0) AND (age <= 17))))),
    CONSTRAINT travelers_traveler_type_check CHECK (((traveler_type)::text = ANY ((ARRAY['adult'::character varying, 'child'::character varying])::text[])))
);

CREATE TABLE public.trip_interests (
    trip_id integer NOT NULL,
    category_id integer NOT NULL
);

CREATE TABLE public.trip_places (
    id integer GENERATED ALWAYS AS IDENTITY,
    trip_id integer NOT NULL,
    place_id integer NOT NULL,
    day_number integer NOT NULL,
    visit_order integer NOT NULL,
    visit_time time without time zone,
    duration_minutes integer,
    estimated_cost numeric(12,2),
    notes text,
    CONSTRAINT trip_places_day_number_check CHECK ((day_number >= 1)),
    CONSTRAINT trip_places_duration_minutes_check CHECK ((duration_minutes > 0)),
    CONSTRAINT trip_places_estimated_cost_check CHECK ((estimated_cost >= (0)::numeric)),
    CONSTRAINT trip_places_visit_order_check CHECK ((visit_order >= 1))
);

CREATE TABLE public.trip_preferences (
    trip_id integer NOT NULL,
    need_accommodation boolean DEFAULT false NOT NULL,
    rooms_count integer,
    need_flight boolean DEFAULT false NOT NULL,
    need_bus boolean DEFAULT false NOT NULL,
    departure_city_id integer,
    has_pets boolean DEFAULT false NOT NULL,
    need_train boolean DEFAULT false NOT NULL,
    travel_pace character varying(10) DEFAULT 'balanced' NOT NULL,
    CONSTRAINT check_transport_departure CHECK ((((need_flight OR need_bus OR need_train) AND (departure_city_id IS NOT NULL)) OR ((NOT need_flight) AND (NOT need_bus) AND (NOT need_train) AND (departure_city_id IS NULL)))),
    CONSTRAINT trip_preferences_check CHECK ((((need_accommodation = true) AND (rooms_count IS NOT NULL) AND (rooms_count >= 1)) OR ((need_accommodation = false) AND (rooms_count IS NULL)))),
    CONSTRAINT trip_preferences_travel_pace_check CHECK (travel_pace IN ('relaxed', 'balanced', 'active'))
);

CREATE TABLE public.accommodation_offers (
    id integer GENERATED ALWAYS AS IDENTITY,
    trip_id integer NOT NULL,
    external_id text,
    name character varying(255) NOT NULL,
    accommodation_type character varying(100),
    description text,
    address text,
    latitude double precision,
    longitude double precision,
    check_in date NOT NULL,
    check_out date NOT NULL,
    price_per_night numeric(12,2),
    total_price numeric(12,2),
    currency character varying(3) NOT NULL,
    rating numeric(3,2),
    reviews_count integer,
    pet_friendly boolean,
    amenities text[],
    image_url text,
    booking_url text,
    provider character varying(100),
    is_selected boolean DEFAULT false NOT NULL,
    fetched_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    price_per_night_tax_status text,
    total_price_tax_status text,
    website_url text,
    property_url text,
    CONSTRAINT accommodation_offers_check CHECK ((check_out > check_in)),
    CONSTRAINT accommodation_offers_price_per_night_check CHECK ((price_per_night >= (0)::numeric)),
    CONSTRAINT accommodation_offers_rating_check CHECK (((rating >= (0)::numeric) AND (rating <= (5)::numeric))),
    CONSTRAINT accommodation_offers_reviews_count_check CHECK ((reviews_count >= 0)),
    CONSTRAINT accommodation_offers_total_price_check CHECK ((total_price >= (0)::numeric)),
    CONSTRAINT accommodation_nightly_tax_status_check CHECK (
        (price_per_night IS NULL) = (price_per_night_tax_status IS NULL)
        AND (price_per_night_tax_status IS NULL OR price_per_night_tax_status IN ('after_tax', 'before_tax', 'unspecified'))
    ),
    CONSTRAINT accommodation_total_tax_status_check CHECK (
        (total_price IS NULL) = (total_price_tax_status IS NULL)
        AND (total_price_tax_status IS NULL OR total_price_tax_status IN ('after_tax', 'before_tax', 'unspecified'))
    )
);

CREATE TABLE public.transport_offers (
    id integer GENERATED ALWAYS AS IDENTITY,
    trip_id integer NOT NULL,
    external_id text,
    transport_type character varying(10) NOT NULL,
    direction character varying(10) NOT NULL,
    departure_city_id integer NOT NULL,
    arrival_city_id integer NOT NULL,
    departure_station text,
    arrival_station text,
    departure_time timestamp with time zone NOT NULL,
    arrival_time timestamp with time zone NOT NULL,
    duration_minutes integer NOT NULL,
    stops integer DEFAULT 0 NOT NULL,
    operator character varying(255),
    operator_logo text,
    price numeric(12,2),
    currency character varying(3) NOT NULL,
    travel_class character varying(100),
    tickets_left integer,
    pet_friendly boolean,
    booking_url text,
    source character varying(100) NOT NULL,
    is_selected boolean DEFAULT false NOT NULL,
    fetched_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    price_basis text,
    search_url text,
    provider_details jsonb,
    CONSTRAINT transport_offers_check CHECK ((arrival_time > departure_time)),
    CONSTRAINT transport_offers_direction_check CHECK (((direction)::text = ANY ((ARRAY['outbound'::character varying, 'return'::character varying])::text[]))),
    CONSTRAINT transport_offers_duration_minutes_check CHECK ((duration_minutes > 0)),
    CONSTRAINT transport_offers_price_check CHECK ((price >= (0)::numeric)),
    CONSTRAINT transport_offers_price_basis_check CHECK (
        price_basis IS NULL OR (price IS NOT NULL AND price_basis IN ('unknown', 'per_passenger', 'group'))
    ),
    CONSTRAINT transport_offers_provider_details_check CHECK (jsonb_typeof(provider_details) = 'object'),
    CONSTRAINT transport_offers_stops_check CHECK ((stops >= 0)),
    CONSTRAINT transport_offers_tickets_left_check CHECK ((tickets_left >= 0)),
    CONSTRAINT transport_offers_transport_type_check CHECK (((transport_type)::text = ANY ((ARRAY['flight'::character varying, 'bus'::character varying, 'train'::character varying])::text[])))
);

CREATE TABLE public.transport_segments (
    id integer GENERATED ALWAYS AS IDENTITY,
    transport_offer_id integer NOT NULL,
    segment_order integer NOT NULL,
    transport_type character varying(10) NOT NULL,
    departure_city character varying(150),
    arrival_city character varying(150),
    departure_station text,
    arrival_station text,
    departure_latitude double precision,
    departure_longitude double precision,
    arrival_latitude double precision,
    arrival_longitude double precision,
    departure_time timestamp with time zone NOT NULL,
    arrival_time timestamp with time zone NOT NULL,
    departure_timezone character varying(100),
    arrival_timezone character varying(100),
    duration_minutes integer,
    operator character varying(255),
    service_number character varying(100),
    operator_logo text,
    travel_class character varying(100),
    CONSTRAINT transport_segments_check CHECK ((arrival_time > departure_time)),
    CONSTRAINT transport_segments_duration_minutes_check CHECK ((duration_minutes > 0)),
    CONSTRAINT transport_segments_segment_order_check CHECK ((segment_order > 0)),
    CONSTRAINT transport_segments_transport_type_check CHECK (((transport_type)::text = ANY ((ARRAY['flight'::character varying, 'bus'::character varying, 'train'::character varying])::text[])))
);

ALTER TABLE ONLY public.accommodation_offers
    ADD CONSTRAINT accommodation_offers_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.categories
    ADD CONSTRAINT categories_name_key UNIQUE (name);

ALTER TABLE ONLY public.categories
    ADD CONSTRAINT categories_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.cities
    ADD CONSTRAINT cities_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.countries
    ADD CONSTRAINT countries_code_key UNIQUE (code);

ALTER TABLE ONLY public.countries
    ADD CONSTRAINT countries_name_key UNIQUE (name);

ALTER TABLE ONLY public.countries
    ADD CONSTRAINT countries_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.place_categories
    ADD CONSTRAINT place_categories_pkey PRIMARY KEY (place_id, category_id);

ALTER TABLE ONLY public.places
    ADD CONSTRAINT places_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.places
    ADD CONSTRAINT places_source_external_id_key UNIQUE (source, external_id);

ALTER TABLE ONLY public.transport_offers
    ADD CONSTRAINT transport_offers_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.transport_segments
    ADD CONSTRAINT transport_segments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.transport_segments
    ADD CONSTRAINT transport_segments_transport_offer_id_segment_order_key UNIQUE (transport_offer_id, segment_order);

ALTER TABLE ONLY public.travelers
    ADD CONSTRAINT travelers_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.trip_interests
    ADD CONSTRAINT trip_interests_pkey PRIMARY KEY (trip_id, category_id);

ALTER TABLE ONLY public.trip_places
    ADD CONSTRAINT trip_places_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.trip_places
    ADD CONSTRAINT trip_places_trip_id_day_number_visit_order_key UNIQUE (trip_id, day_number, visit_order);

ALTER TABLE ONLY public.trip_preferences
    ADD CONSTRAINT trip_preferences_pkey PRIMARY KEY (trip_id);

ALTER TABLE ONLY public.trips
    ADD CONSTRAINT trips_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_email_key UNIQUE (email);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

-- Зовнішні ключі потребують уже створених таблиць і ключів.
ALTER TABLE ONLY public.accommodation_offers
    ADD CONSTRAINT accommodation_offers_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.cities
    ADD CONSTRAINT cities_country_id_fkey FOREIGN KEY (country_id) REFERENCES public.countries(id);

ALTER TABLE ONLY public.place_categories
    ADD CONSTRAINT place_categories_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.place_categories
    ADD CONSTRAINT place_categories_place_id_fkey FOREIGN KEY (place_id) REFERENCES public.places(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.places
    ADD CONSTRAINT places_city_id_fkey FOREIGN KEY (city_id) REFERENCES public.cities(id);

ALTER TABLE ONLY public.transport_offers
    ADD CONSTRAINT transport_offers_arrival_city_id_fkey FOREIGN KEY (arrival_city_id) REFERENCES public.cities(id);

ALTER TABLE ONLY public.transport_offers
    ADD CONSTRAINT transport_offers_departure_city_id_fkey FOREIGN KEY (departure_city_id) REFERENCES public.cities(id);

ALTER TABLE ONLY public.transport_offers
    ADD CONSTRAINT transport_offers_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.transport_segments
    ADD CONSTRAINT transport_segments_transport_offer_id_fkey FOREIGN KEY (transport_offer_id) REFERENCES public.transport_offers(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.travelers
    ADD CONSTRAINT travelers_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.trip_interests
    ADD CONSTRAINT trip_interests_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.trip_interests
    ADD CONSTRAINT trip_interests_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.trip_places
    ADD CONSTRAINT trip_places_place_id_fkey FOREIGN KEY (place_id) REFERENCES public.places(id);

ALTER TABLE ONLY public.trip_places
    ADD CONSTRAINT trip_places_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.trip_preferences
    ADD CONSTRAINT trip_preferences_departure_city_id_fkey FOREIGN KEY (departure_city_id) REFERENCES public.cities(id);

ALTER TABLE ONLY public.trip_preferences
    ADD CONSTRAINT trip_preferences_trip_id_fkey FOREIGN KEY (trip_id) REFERENCES public.trips(id) ON DELETE CASCADE;

ALTER TABLE ONLY public.trips
    ADD CONSTRAINT trips_city_id_fkey FOREIGN KEY (city_id) REFERENCES public.cities(id);

ALTER TABLE ONLY public.trips
    ADD CONSTRAINT trips_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;

CREATE INDEX idx_accommodation_price ON public.accommodation_offers USING btree (trip_id, total_price);
CREATE INDEX idx_cities_country ON public.cities USING btree (country_id);
CREATE INDEX idx_place_categories_category ON public.place_categories USING btree (category_id);
CREATE INDEX idx_places_city ON public.places USING btree (city_id);
CREATE INDEX idx_places_popularity ON public.places USING btree (city_id, popularity_views DESC NULLS LAST);
CREATE INDEX idx_places_wikidata ON public.places USING btree (wikidata_id);
CREATE INDEX idx_transport_search ON public.transport_offers USING btree (trip_id, transport_type, direction, price);
CREATE INDEX idx_travelers_trip ON public.travelers USING btree (trip_id);
CREATE INDEX idx_trip_places_trip ON public.trip_places USING btree (trip_id);
CREATE INDEX idx_trips_user ON public.trips USING btree (user_id);

ALTER TABLE public.accommodation_offers
    ADD CONSTRAINT accommodation_trip_offer_key UNIQUE (trip_id, id);

ALTER TABLE public.transport_offers
    ADD CONSTRAINT transport_trip_direction_offer_key UNIQUE (trip_id, direction, id);

CREATE TABLE public.trip_plan_results (
    trip_id integer PRIMARY KEY REFERENCES public.trips(id) ON DELETE CASCADE,
    request_id uuid UNIQUE NOT NULL,
    attempt_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'partial', 'failed')),
    stage text NOT NULL,
    queued_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at timestamptz,
    finished_at timestamptz,
    -- Дані останнього опублікованого плану переживають невдалу повторну спробу.
    saved_at timestamptz,
    result_status text CHECK (result_status IN ('completed', 'partial')),
    accommodation_id integer,
    outbound_id integer,
    return_id integer,
    outbound_direction varchar(10) GENERATED ALWAYS AS ('outbound') STORED,
    return_direction varchar(10) GENERATED ALWAYS AS ('return') STORED,
    arrival_at timestamptz,
    departure_at timestamptz,
    city_start timestamp,
    city_end timestamp,
    known_cost numeric CHECK (known_cost >= 0),
    estimated_cost numeric CHECK (estimated_cost >= 0),
    reserve numeric CHECK (reserve >= 0),
    currency varchar(3),
    costs jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(costs) = 'array'),
    recommendations jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(recommendations) = 'object'),
    warnings jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(warnings) = 'array'),
    evenings jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(evenings) = 'array'),
    FOREIGN KEY (trip_id, accommodation_id) REFERENCES public.accommodation_offers(trip_id, id),
    FOREIGN KEY (trip_id, outbound_direction, outbound_id)
        REFERENCES public.transport_offers(trip_id, direction, id),
    FOREIGN KEY (trip_id, return_direction, return_id)
        REFERENCES public.transport_offers(trip_id, direction, id)
);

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
