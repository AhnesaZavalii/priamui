BEGIN;

ALTER TABLE public.accommodation_offers
    ADD COLUMN price_per_night_tax_status text,
    ADD COLUMN total_price_tax_status text,
    ADD COLUMN website_url text,
    ADD COLUMN property_url text;

UPDATE public.accommodation_offers
SET price_per_night_tax_status = CASE WHEN price_per_night IS NOT NULL THEN 'unspecified' END,
    total_price_tax_status = CASE WHEN total_price IS NOT NULL THEN 'unspecified' END
WHERE price_per_night IS NOT NULL OR total_price IS NOT NULL;

ALTER TABLE public.accommodation_offers
    ADD CONSTRAINT accommodation_nightly_tax_status_check CHECK (
        (price_per_night IS NULL) = (price_per_night_tax_status IS NULL)
        AND (price_per_night_tax_status IS NULL OR price_per_night_tax_status IN ('after_tax', 'before_tax', 'unspecified'))
    ),
    ADD CONSTRAINT accommodation_total_tax_status_check CHECK (
        (total_price IS NULL) = (total_price_tax_status IS NULL)
        AND (total_price_tax_status IS NULL OR total_price_tax_status IN ('after_tax', 'before_tax', 'unspecified'))
    );

COMMIT;
