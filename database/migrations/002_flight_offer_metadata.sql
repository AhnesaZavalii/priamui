BEGIN;

ALTER TABLE public.transport_offers
    ADD COLUMN price_basis text,
    ADD COLUMN search_url text,
    ADD CONSTRAINT transport_offers_price_basis_check CHECK (
        price_basis IS NULL OR (price IS NOT NULL AND price_basis IN ('unknown', 'per_passenger', 'group'))
    );

ALTER TABLE public.transport_segments
    ADD COLUMN operator_logo text,
    ADD COLUMN travel_class character varying(100);

COMMIT;
