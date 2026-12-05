CREATE TABLE chains (
    id uuid PRIMARY KEY,
    name text NOT NULL
);
CREATE TABLE regions (
    id uuid PRIMARY KEY,
    chain_id uuid NOT NULL REFERENCES chains,
    code text NOT NULL,
    name text NOT NULL,
    UNIQUE (chain_id, code),
    UNIQUE (chain_id, id)
);
CREATE TABLE stores (
    id uuid PRIMARY KEY,
    chain_id uuid NOT NULL REFERENCES chains,
    region_id uuid NOT NULL,
    code text NOT NULL,
    name text NOT NULL,
    timezone text NOT NULL,
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    UNIQUE (chain_id, code),
    UNIQUE (chain_id, id),
    FOREIGN KEY (chain_id, region_id) REFERENCES regions (chain_id, id)
);
CREATE TABLE staff (
    id uuid PRIMARY KEY,
    chain_id uuid NOT NULL REFERENCES chains,
    username text NOT NULL UNIQUE CHECK (username = lower(username)),
    password_hash text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    member_service boolean NOT NULL DEFAULT false,
    member_audit boolean NOT NULL DEFAULT false,
    UNIQUE (chain_id, id)
);
CREATE TABLE staff_store_roles (
    staff_id uuid PRIMARY KEY,
    chain_id uuid NOT NULL,
    role text NOT NULL,
    store_id uuid,
    region_id uuid,
    FOREIGN KEY (chain_id, staff_id) REFERENCES staff (chain_id, id),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (chain_id, region_id) REFERENCES regions (chain_id, id),
    CHECK (
        (role IN ('employee', 'store_manager') AND store_id IS NOT NULL AND region_id IS NULL)
        OR (role = 'regional_manager' AND store_id IS NULL AND region_id IS NOT NULL)
        OR (role = 'headquarters' AND store_id IS NULL AND region_id IS NULL)
    )
);
CREATE TABLE staff_sessions (
    token_hash text PRIMARY KEY,
    staff_id uuid NOT NULL REFERENCES staff,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);
CREATE INDEX staff_sessions_expiry ON staff_sessions (expires_at);

CREATE TABLE request_limits (
    key_hash text PRIMARY KEY,
    bucket bigint NOT NULL,
    attempts integer NOT NULL CHECK (attempts > 0)
);
CREATE TABLE devices (
    id uuid PRIMARY KEY,
    store_id uuid NOT NULL REFERENCES stores,
    name text NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT now(),
    camera_state text NOT NULL DEFAULT 'paused' CHECK (camera_state IN ('running','paused','error')),
    last_seen_at timestamptz,
    last_processed_at timestamptz,
    outbox_depth integer NOT NULL DEFAULT 0 CHECK (outbox_depth >= 0),
    clock_skew_seconds integer NOT NULL DEFAULT 0,
    version text,
    UNIQUE (store_id, id)
);
CREATE TABLE device_credentials (
    device_id uuid PRIMARY KEY REFERENCES devices,
    key_hash text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    can_count boolean NOT NULL DEFAULT false,
    can_member boolean NOT NULL DEFAULT false,
    can_pos boolean NOT NULL DEFAULT false
);
CREATE TABLE work_grants (
    id uuid PRIMARY KEY,
    store_id uuid NOT NULL,
    device_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    session_hash text NOT NULL REFERENCES staff_sessions,
    role text NOT NULL CHECK (role IN ('employee','store_manager')),
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > issued_at),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id)
);
CREATE INDEX work_grants_expiry ON work_grants (expires_at);

CREATE TABLE members (
    id uuid PRIMARY KEY,
    chain_id uuid NOT NULL REFERENCES chains,
    member_no text NOT NULL,
    code_hash text NOT NULL,
    display_name text NOT NULL,
    phone_last4 text NOT NULL CHECK (phone_last4 ~ '^[0-9]{4}$'),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chain_id, member_no),
    UNIQUE (chain_id, code_hash),
    UNIQUE (chain_id, id)
);
CREATE TABLE face_consents (
    chain_id uuid NOT NULL,
    member_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    disclosure_version text NOT NULL,
    granted_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    store_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    PRIMARY KEY (member_id, revision),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id)
);
CREATE TABLE face_templates (
    chain_id uuid NOT NULL,
    member_id uuid PRIMARY KEY,
    consent_revision integer NOT NULL,
    model_version text NOT NULL,
    key_version text NOT NULL,
    ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) = 1052),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (member_id, consent_revision) REFERENCES face_consents (member_id, revision)
);
CREATE INDEX face_templates_chain_model ON face_templates (chain_id, model_version);
CREATE TABLE face_match_sessions (
    token_hash text PRIMARY KEY,
    chain_id uuid NOT NULL,
    store_id uuid NOT NULL,
    device_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    session_hash text NOT NULL,
    member_id uuid NOT NULL,
    consent_revision integer NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id),
    FOREIGN KEY (member_id, consent_revision) REFERENCES face_consents (member_id, revision)
);
CREATE INDEX face_matches_member ON face_match_sessions (member_id);
CREATE INDEX face_matches_expiry ON face_match_sessions (expires_at);

CREATE TABLE member_checks (
    id uuid PRIMARY KEY,
    chain_id uuid NOT NULL,
    store_id uuid NOT NULL,
    device_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    session_hash text NOT NULL,
    member_id uuid NOT NULL,
    consent_revision integer,
    check_request_id uuid NOT NULL,
    request_hash text NOT NULL,
    source text NOT NULL,
    verified_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > verified_at),
    CHECK ((source = 'code' AND consent_revision IS NULL) OR (source = 'face' AND consent_revision IS NOT NULL)),
    UNIQUE (store_id, device_id, check_request_id),
    UNIQUE (store_id, id),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id),
    FOREIGN KEY (member_id, consent_revision) REFERENCES face_consents (member_id, revision)
);
CREATE INDEX member_checks_member ON member_checks (member_id, verified_at);
CREATE TABLE member_spend_totals (
    chain_id uuid NOT NULL,
    member_id uuid NOT NULL,
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    purchase_count bigint NOT NULL CHECK (purchase_count >= 0),
    net_minor numeric(24, 0) NOT NULL CHECK (net_minor >= 0),
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (chain_id, member_id, currency),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id)
);
CREATE TABLE member_access_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chain_id uuid NOT NULL,
    store_id uuid NOT NULL,
    device_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    member_id uuid,
    action text NOT NULL,
    result text NOT NULL,
    consent_revision integer,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id)
);
CREATE INDEX member_audit_chain_time ON member_access_audit (chain_id, recorded_at DESC);
