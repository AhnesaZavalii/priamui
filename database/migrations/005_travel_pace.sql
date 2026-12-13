BEGIN;

ALTER TABLE public.trip_preferences
    ADD COLUMN travel_pace character varying(10) NOT NULL DEFAULT 'balanced',
    ADD CONSTRAINT trip_preferences_travel_pace_check CHECK (travel_pace IN ('relaxed', 'balanced', 'active'));

COMMIT;
