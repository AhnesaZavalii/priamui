BEGIN;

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

COMMIT;
