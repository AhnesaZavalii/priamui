BEGIN;

ALTER TABLE public.transport_offers
    ADD COLUMN provider_details jsonb,
    ADD CONSTRAINT transport_offers_provider_details_check CHECK (jsonb_typeof(provider_details) = 'object');

COMMIT;
