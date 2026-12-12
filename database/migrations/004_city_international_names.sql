BEGIN;

ALTER TABLE public.cities
    ADD COLUMN international_name character varying(150),
    ADD COLUMN geonames_id bigint,
    ADD CONSTRAINT cities_geonames_id_positive CHECK (geonames_id > 0),
    ADD CONSTRAINT cities_geonames_id_key UNIQUE (geonames_id);

COMMIT;
