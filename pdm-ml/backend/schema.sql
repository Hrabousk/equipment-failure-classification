
CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    login         VARCHAR(64) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name     VARCHAR(200) NOT NULL,
    role          VARCHAR(16) NOT NULL CHECK (role IN ('admin','engineer')),
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(254);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique ON users (LOWER(email));
CREATE TABLE IF NOT EXISTS email_codes (
    email VARCHAR(254) NOT NULL,
    purpose TEXT NOT NULL,
    salt TEXT NOT NULL,
    digest TEXT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    attempts INT NOT NULL DEFAULT 0,
    PRIMARY KEY (email, purpose)
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS equipment (
    id           SERIAL PRIMARY KEY,
    name         VARCHAR(200) NOT NULL,
    machine_type CHAR(1) NOT NULL CHECK (machine_type IN ('L','M','H')),
    description  TEXT NOT NULL DEFAULT '',
    status       VARCHAR(16) NOT NULL DEFAULT 'ok' CHECK (status IN ('ok','alarm','maintenance')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS sensors (
    id           SERIAL PRIMARY KEY,
    equipment_id INT NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    parameter    VARCHAR(32) NOT NULL,
    unit         VARCHAR(16) NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry (
    time         TIMESTAMPTZ NOT NULL,
    equipment_id INT NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    air_temp     DOUBLE PRECISION NOT NULL,
    process_temp DOUBLE PRECISION NOT NULL,
    rpm          DOUBLE PRECISION NOT NULL,
    torque       DOUBLE PRECISION NOT NULL,
    tool_wear    DOUBLE PRECISION NOT NULL,
    failure_prob DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS telemetry_eq_time ON telemetry (equipment_id, time DESC);
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS operating_state VARCHAR(16) NOT NULL DEFAULT 'running';
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS simulation_scale DOUBLE PRECISION NOT NULL DEFAULT 1;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS rule_alarm BOOLEAN NOT NULL DEFAULT FALSE;
CREATE TABLE IF NOT EXISTS incidents (
    id           SERIAL PRIMARY KEY,
    equipment_id INT NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
    detected_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    failure_type VARCHAR(8) NOT NULL,
    risk         DOUBLE PRECISION NOT NULL,
    status       VARCHAR(16) NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new','confirmed','rejected','closed','normalized')),
    reviewed_by  INT REFERENCES users(id),
    reviewed_at  TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS spare_parts (
    id         SERIAL PRIMARY KEY,
    sku        VARCHAR(64) UNIQUE NOT NULL,
    name       VARCHAR(200) NOT NULL,
    category   VARCHAR(100) NOT NULL DEFAULT '',
    stock      INT NOT NULL DEFAULT 0 CHECK (stock >= 0),
    base_price NUMERIC(12,2) NOT NULL CHECK (base_price >= 0)
);
ALTER TABLE spare_parts ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE;
CREATE TABLE IF NOT EXISTS currencies (
    code        CHAR(3) PRIMARY KEY,
    rate_to_byn NUMERIC(12,6) NOT NULL CHECK (rate_to_byn > 0),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id  INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    part_id  INT NOT NULL REFERENCES spare_parts(id) ON DELETE CASCADE,
    qty      INT NOT NULL CHECK (qty > 0),
    added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, part_id)
);
CREATE TABLE IF NOT EXISTS work_orders (
    id           SERIAL PRIMARY KEY,
    number       VARCHAR(32) UNIQUE NOT NULL,
    incident_id  INT REFERENCES incidents(id) ON DELETE SET NULL,
    user_id      INT NOT NULL REFERENCES users(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status       VARCHAR(16) NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new','in_progress','done','cancelled')),
    currency     CHAR(3) NOT NULL REFERENCES currencies(code),
    rate_to_byn  NUMERIC(12,6) NOT NULL,
    discount_pct NUMERIC(5,2) NOT NULL DEFAULT 0,
    total_byn    NUMERIC(14,2) NOT NULL,
    total        NUMERIC(14,2) NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    order_id    INT NOT NULL REFERENCES work_orders(id) ON DELETE CASCADE,
    part_id     INT NOT NULL REFERENCES spare_parts(id),
    qty         INT NOT NULL CHECK (qty > 0),
    price_fixed NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (order_id, part_id)
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id         BIGSERIAL PRIMARY KEY,
    user_id    INT REFERENCES users(id) ON DELETE SET NULL,
    action     VARCHAR(32) NOT NULL,
    table_name VARCHAR(32) NOT NULL,
    details    JSONB NOT NULL DEFAULT '{}'::jsonb,
    time       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS diagnostic_source TEXT NOT NULL DEFAULT 'ml';
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS diagnostic_details JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS severity TEXT NOT NULL DEFAULT 'critical';
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS critical_at TIMESTAMPTZ;
ALTER TABLE equipment DROP CONSTRAINT IF EXISTS equipment_status_check;
ALTER TABLE equipment ADD CONSTRAINT equipment_status_check CHECK (status IN ('ok','warning','alarm','maintenance'));
ALTER TABLE equipment ADD COLUMN IF NOT EXISTS protection_latched BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE equipment ADD COLUMN IF NOT EXISTS repair_seq BIGINT NOT NULL DEFAULT 0;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS production_model TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS diagnostic_level TEXT NOT NULL DEFAULT 'normal';
CREATE TABLE IF NOT EXISTS ml_config (
    id int PRIMARY KEY CHECK(id=1), model text NOT NULL CHECK(model IN ('RF','MLP')),
    target int NOT NULL
);
ALTER TABLE ml_config DROP CONSTRAINT IF EXISTS ml_config_target_check;
ALTER TABLE ml_config ADD CONSTRAINT ml_config_target_check
    CHECK (target IN (70,80,90) OR (target=95 AND model='MLP'));
INSERT INTO ml_config VALUES(1,'MLP',80) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS simulation_runs (
    id serial PRIMARY KEY, equipment_id int NOT NULL REFERENCES equipment(id),
    scenario text NOT NULL, failure_type text NOT NULL, start_sample_id int NOT NULL,
    target_sample_id int NOT NULL, seed int NOT NULL, model text NOT NULL, target int NOT NULL,
    replay_of int REFERENCES simulation_runs(id), step int NOT NULL DEFAULT -1,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
    warning_step int, predicted text, outcome text
);
CREATE UNIQUE INDEX IF NOT EXISTS one_run ON simulation_runs(equipment_id) WHERE finished_at IS NULL;
CREATE TABLE IF NOT EXISTS simulator_controls (
    equipment_id int PRIMARY KEY REFERENCES equipment(id) ON DELETE CASCADE,
    heartbeat_at timestamptz, hits int DEFAULT 0, clear_ticks int DEFAULT 0
);
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS run_id int;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS step int;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS product_type text;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS prediction text;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS risk_threshold float8;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS probabilities float8[];
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS run_id int REFERENCES simulation_runs(id);
