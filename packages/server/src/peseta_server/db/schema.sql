CREATE EXTENSION IF NOT EXISTS postgis;

-- 1. Histórico PVPC (ESIOS / REE)
CREATE TABLE IF NOT EXISTS pvpc_hourly (
    ts_utc          TIMESTAMPTZ NOT NULL,
    geo_id          SMALLINT NOT NULL,
    price_eur_kwh   NUMERIC(10, 6) NOT NULL,
    period          CHAR(2) NOT NULL CHECK (period IN ('P1', 'P2', 'P3')),
    PRIMARY KEY (ts_utc, geo_id)
);

-- 2. Catálogo CNMC con patrón Last-Known-Good (LKG)
CREATE TABLE IF NOT EXISTS cnmc_snapshots (
    snapshot_id     BIGSERIAL PRIMARY KEY,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status          TEXT NOT NULL CHECK (status IN ('valid', 'rejected')),
    offer_count     INTEGER NOT NULL DEFAULT 0,
    is_lkg          BOOLEAN NOT NULL DEFAULT FALSE,
    error_detail    TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cnmc_single_lkg
    ON cnmc_snapshots (is_lkg)
    WHERE is_lkg = TRUE;

CREATE TABLE IF NOT EXISTS cnmc_offers (
    snapshot_id     BIGINT NOT NULL REFERENCES cnmc_snapshots(snapshot_id) ON DELETE CASCADE,
    offer_id        TEXT NOT NULL,
    marketer        TEXT NOT NULL,
    tariff_name     TEXT NOT NULL,
    mode            TEXT NOT NULL DEFAULT 'three_periods',
    energy_p1       NUMERIC(10, 6) NOT NULL,
    energy_p2       NUMERIC(10, 6) NOT NULL,
    energy_p3       NUMERIC(10, 6) NOT NULL,
    power_p1_day    NUMERIC(10, 6) NOT NULL,
    power_p2_day    NUMERIC(10, 6) NOT NULL,
    indexed_fee_eur_month NUMERIC(10, 4) NOT NULL DEFAULT 0,
    conditions_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    valid_from      DATE,
    PRIMARY KEY (snapshot_id, offer_id)
);

ALTER TABLE cnmc_snapshots ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'curated_fallback';
ALTER TABLE cnmc_offers ADD COLUMN IF NOT EXISTS permanence_months INTEGER NOT NULL DEFAULT 0;

-- 2b. Catálogo de tarifas de Gas Natural con patrón Last-Known-Good (LKG)
CREATE TABLE IF NOT EXISTS gas_tariff_snapshots (
    snapshot_id     BIGSERIAL PRIMARY KEY,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status          TEXT NOT NULL CHECK (status IN ('valid', 'rejected')),
    source          TEXT NOT NULL DEFAULT 'curated_fallback',
    offer_count     INTEGER NOT NULL DEFAULT 0,
    is_lkg          BOOLEAN NOT NULL DEFAULT FALSE,
    error_detail    TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_gas_single_lkg
    ON gas_tariff_snapshots (is_lkg)
    WHERE is_lkg = TRUE;

CREATE TABLE IF NOT EXISTS gas_tariff_offers (
    snapshot_id       BIGINT NOT NULL REFERENCES gas_tariff_snapshots(snapshot_id) ON DELETE CASCADE,
    offer_id          TEXT NOT NULL,
    marketer          TEXT NOT NULL,
    tariff_name       TEXT NOT NULL,
    tariff_type       TEXT NOT NULL CHECK (tariff_type IN ('TUR', 'FREE_MARKET')),
    pricing_mode      TEXT NOT NULL DEFAULT 'fija',
    toll              TEXT NOT NULL CHECK (toll IN ('RL1', 'RL2', 'RL3')),
    fixed_eur_month   NUMERIC(10, 6),
    fixed_eur_day     NUMERIC(10, 6),
    variable_eur_kwh  NUMERIC(10, 6) NOT NULL,
    permanence_months INTEGER NOT NULL DEFAULT 0,
    conditions_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    valid_from        DATE,
    PRIMARY KEY (snapshot_id, offer_id)
);

-- 3. Gasolineras MITECO + histórico diario de precios
CREATE TABLE IF NOT EXISTS fuel_stations (
    station_id      TEXT PRIMARY KEY,
    rotulo          TEXT NOT NULL,
    municipality    TEXT NOT NULL,
    province        TEXT NOT NULL,
    address         TEXT NOT NULL DEFAULT '',
    schedule        TEXT,
    geog            GEOGRAPHY(Point, 4326) NOT NULL,
    latest_prices   JSONB NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fuel_stations_geog
    ON fuel_stations USING GIST (geog);

CREATE TABLE IF NOT EXISTS fuel_prices_history (
    station_id      TEXT NOT NULL REFERENCES fuel_stations(station_id),
    recorded_date   DATE NOT NULL,
    fuel_type       TEXT NOT NULL,
    price_eur_l     NUMERIC(6, 4) NOT NULL,
    PRIMARY KEY (station_id, recorded_date, fuel_type)
);

-- 4. Caché persistente de geocodificación (Photon / Nominatim)
CREATE TABLE IF NOT EXISTS geocode_cache (
    query_norm      TEXT PRIMARY KEY,
    lat             DOUBLE PRECISION NOT NULL,
    lon             DOUBLE PRECISION NOT NULL,
    display_name    TEXT NOT NULL,
    provider        TEXT NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL
);
