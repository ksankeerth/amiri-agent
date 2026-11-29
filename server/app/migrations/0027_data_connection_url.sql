-- The institution's data can again come from its own API (a Metrics Spec reference API at an address), next to an
-- imported file: one source at a time, in the same one-row ops.data_connection. An address row keeps the address, an
-- optional OpenAPI document address, and an optional key (the header it goes in, and its value encrypted with
-- DATA_SECRET_KEY; never returned). Imported rows are untouched (their new columns stay NULL).
-- Written to run again safely (tests/test_import.py runs 0023, 0026 and this one over each other).

ALTER TABLE ops.data_connection
    ADD COLUMN IF NOT EXISTS base_url    text,
    ADD COLUMN IF NOT EXISTS openapi_url text,
    ADD COLUMN IF NOT EXISTS auth_header text,
    ADD COLUMN IF NOT EXISTS auth_value  bytea;   -- encrypted with DATA_SECRET_KEY; never returned

ALTER TABLE ops.data_connection DROP CONSTRAINT IF EXISTS data_connection_source_check;
ALTER TABLE ops.data_connection ADD CONSTRAINT data_connection_source_check CHECK (source IN ('imported', 'url'));

ALTER TABLE ops.data_connection DROP CONSTRAINT IF EXISTS data_connection_url_check;
ALTER TABLE ops.data_connection ADD CONSTRAINT data_connection_url_check CHECK (
    (source = 'url' AND base_url IS NOT NULL AND (auth_value IS NULL OR auth_header IS NOT NULL))
    OR (source = 'imported' AND base_url IS NULL AND openapi_url IS NULL AND auth_header IS NULL AND auth_value IS NULL));
