-- Avanoa One reference dataset: one schema for SQLite and PostgreSQL.
-- {{JSON}} becomes JSON in SQLite and JSONB in PostgreSQL; everything else is shared.
-- Empty strings from the source are stored as NULL. Images are files; asset_path columns
-- point at assets.path, relative to the assets/ folder shipped next to the database.

CREATE TABLE dataset_release (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE countries (
    code TEXT PRIMARY KEY,              -- ISO 3166-1 alpha-2
    name TEXT
);

CREATE TABLE assets (
    path   TEXT PRIMARY KEY,            -- e.g. airlines/DAL/logo.png
    sha256 TEXT NOT NULL,
    mime   TEXT NOT NULL,
    width  INTEGER,
    height INTEGER,
    bytes  INTEGER NOT NULL
);
CREATE INDEX assets_sha256 ON assets (sha256);

CREATE TABLE airlines (
    key                   TEXT PRIMARY KEY, -- ICAO code, or named:<uuid> for operators without one
    icao                  TEXT,
    iata                  TEXT,
    callsign              TEXT,
    name                  TEXT,
    full_name             TEXT,
    display_name          TEXT,
    short_name            TEXT,
    short_description     TEXT,
    special_description   TEXT,
    country_code          TEXT REFERENCES countries (code),
    registered_in         TEXT,
    is_military           BOOLEAN NOT NULL,
    is_corporate          BOOLEAN NOT NULL,
    icao_ambiguous        BOOLEAN NOT NULL,
    registration_assignment_required BOOLEAN NOT NULL,
    description_en        TEXT,
    description_de        TEXT,
    wikipedia_en          TEXT,
    wikipedia_de          TEXT,
    updated_at            TEXT,
    sources               {{JSON}}         -- Wikipedia licence and attribution for the descriptions
);
CREATE INDEX airlines_icao ON airlines (icao);
CREATE INDEX airlines_iata ON airlines (iata);
CREATE INDEX airlines_country ON airlines (country_code);

CREATE TABLE airline_iata_codes (
    code        TEXT NOT NULL,              -- IATA codes are reused, so one code can map to several airlines
    airline_key TEXT NOT NULL REFERENCES airlines (key),
    PRIMARY KEY (code, airline_key)
);
CREATE INDEX airline_iata_codes_airline ON airline_iata_codes (airline_key);

CREATE TABLE alliances (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    alliance_type  TEXT NOT NULL,           -- passenger | cargo
    description_en TEXT,
    description_de TEXT,
    wikipedia_en   TEXT,
    wikipedia_de   TEXT,
    logo_path      TEXT REFERENCES assets (path)
);

CREATE TABLE alliance_members (
    alliance_id   TEXT NOT NULL REFERENCES alliances (id),
    airline_key   TEXT NOT NULL REFERENCES airlines (key),
    alliance_type TEXT NOT NULL,
    PRIMARY KEY (alliance_id, airline_key)
);
CREATE INDEX alliance_members_airline ON alliance_members (airline_key);

CREATE TABLE aircraft_types (
    icao           TEXT PRIMARY KEY,        -- ICAO type designator, e.g. A21N
    iata           TEXT,
    manufacturer   TEXT,
    model          TEXT,
    name           TEXT,
    livery_name    TEXT,
    category       TEXT,                    -- LandPlane, Helicopter, ...
    engine_count   INTEGER,
    engine_type    TEXT,
    wake_category  TEXT,                    -- L | M | H | J
    radar_symbol   TEXT,                    -- airliner_heavy, airliner_standard, business_jet, ...
    service_role   TEXT,
    length_m       DOUBLE PRECISION,
    height_m       DOUBLE PRECISION,
    wingspan_m     DOUBLE PRECISION,
    mtow_kg        DOUBLE PRECISION,
    range_km       DOUBLE PRECISION,
    range_kind     TEXT,
    typical_seats  TEXT,                    -- free text, e.g. 180-220
    variant_notes  TEXT,
    description_en TEXT,
    description_de TEXT,
    wikipedia_url  TEXT,
    radar_shape    {{JSON}},                -- outline polygon used for map symbols
    sources        {{JSON}},                -- source and licence of each spec value
    wikipedia      {{JSON}}                 -- licence info for the descriptions
);
CREATE INDEX aircraft_types_iata ON aircraft_types (iata);

CREATE TABLE registrations (
    key                       TEXT PRIMARY KEY, -- registration without punctuation, e.g. N512DN
    registration              TEXT NOT NULL,
    aircraft_type             TEXT REFERENCES aircraft_types (icao),
    airline_key               TEXT NOT NULL REFERENCES airlines (key),
    operator                  TEXT,
    service_role              TEXT,
    assignment_confirmed      BOOLEAN,
    livery_filename           TEXT,
    special_name              TEXT,
    special_short_name        TEXT,
    special_short_description TEXT,
    special_description       TEXT,
    special_categories        {{JSON}}
);
CREATE INDEX registrations_registration ON registrations (registration);
CREATE INDEX registrations_airline ON registrations (airline_key);
CREATE INDEX registrations_type ON registrations (aircraft_type);

CREATE TABLE airports (
    id                INTEGER PRIMARY KEY,  -- OurAirports id
    ident             TEXT,
    icao              TEXT,
    iata              TEXT,
    name              TEXT,
    city              TEXT,
    country_code      TEXT REFERENCES countries (code),
    latitude          DOUBLE PRECISION,
    longitude         DOUBLE PRECISION,
    elevation_m       DOUBLE PRECISION,
    type              TEXT,                 -- large_airport, medium_airport, small_airport, heliport, ...
    scheduled_service BOOLEAN NOT NULL,
    passengers        INTEGER,
    passengers_year   INTEGER,
    gates             INTEGER,
    website           TEXT,
    wikipedia_url     TEXT,
    description_en    TEXT,
    description_de    TEXT
);
CREATE INDEX airports_icao ON airports (icao);
CREATE INDEX airports_iata ON airports (iata);
CREATE INDEX airports_ident ON airports (ident);
CREATE INDEX airports_country ON airports (country_code);
CREATE INDEX airports_type ON airports (type);

CREATE TABLE runways (
    airport_id INTEGER NOT NULL REFERENCES airports (id),
    seq        INTEGER NOT NULL,
    ends       TEXT,                        -- e.g. 06L/24R
    length_m   DOUBLE PRECISION,
    width_m    DOUBLE PRECISION,
    surface    TEXT,
    lighted    BOOLEAN,
    closed     BOOLEAN,
    PRIMARY KEY (airport_id, seq)
);

CREATE TABLE places (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    country_code TEXT REFERENCES countries (code),
    latitude     DOUBLE PRECISION NOT NULL,
    longitude    DOUBLE PRECISION NOT NULL,
    timezone     TEXT
);
CREATE INDEX places_name ON places (name);
CREATE INDEX places_country ON places (country_code);

-- Images ------------------------------------------------------------------------------------

CREATE TABLE airline_assets (
    asset_path    TEXT PRIMARY KEY REFERENCES assets (path),
    airline_key   TEXT NOT NULL REFERENCES airlines (key),
    role          TEXT NOT NULL,            -- logo | tail | livery | hero | hero_logo
    aircraft_type TEXT REFERENCES aircraft_types (icao), -- livery and hero: the aircraft shown
    variant       TEXT                      -- hero, hero_logo: morning | day | afternoon | night
);
CREATE INDEX airline_assets_airline ON airline_assets (airline_key, role);

CREATE TABLE aircraft_type_assets (
    asset_path    TEXT PRIMARY KEY REFERENCES assets (path),
    aircraft_type TEXT NOT NULL REFERENCES aircraft_types (icao),
    role          TEXT NOT NULL             -- generic_livery
);
CREATE INDEX aircraft_type_assets_type ON aircraft_type_assets (aircraft_type);

CREATE TABLE registration_assets (
    registration_key TEXT NOT NULL REFERENCES registrations (key),
    asset_path       TEXT NOT NULL REFERENCES assets (path),
    role             TEXT NOT NULL,         -- livery
    PRIMARY KEY (registration_key, asset_path)
);

CREATE TABLE airport_assets (
    asset_path TEXT PRIMARY KEY REFERENCES assets (path),
    airport_id INTEGER NOT NULL REFERENCES airports (id),
    role       TEXT NOT NULL,               -- logo | map
    details    {{JSON}}                     -- map: bounds, projection, licence (OpenStreetMap, ODbL)
);
CREATE INDEX airport_assets_airport ON airport_assets (airport_id);
