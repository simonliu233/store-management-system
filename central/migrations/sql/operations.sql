CREATE TABLE change_requests (
    id uuid PRIMARY KEY,
    store_id uuid NOT NULL REFERENCES stores,
    source_device_id uuid,
    submitted_by uuid NOT NULL REFERENCES staff,
    submitted_role text NOT NULL CHECK (submitted_role IN ('employee','store_manager')),
    submitted_at timestamptz NOT NULL,
    effective_at timestamptz NOT NULL CHECK (effective_at <= submitted_at),
    business_date date NOT NULL,
    kind text NOT NULL CHECK (kind IN ('footfall.adjust','pos.order_paid','pos.refund_issued')),
    payload jsonb NOT NULL,
    request_hash text NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    reviewed_by uuid REFERENCES staff,
    reviewed_at timestamptz,
    review_note text,
    UNIQUE (store_id, id),
    FOREIGN KEY (store_id, source_device_id) REFERENCES devices (store_id, id),
    CHECK ((status = 'pending' AND reviewed_by IS NULL AND reviewed_at IS NULL AND review_note IS NULL)
        OR (status IN ('approved','rejected') AND reviewed_by <> submitted_by
            AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
);
CREATE INDEX changes_store_time ON change_requests (store_id, submitted_at DESC);

CREATE TABLE ingested_events (
    device_id uuid NOT NULL,
    event_id uuid NOT NULL,
    store_id uuid NOT NULL,
    schema_version integer NOT NULL CHECK (schema_version = 1),
    content_hash text NOT NULL,
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, event_id),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id)
);
CREATE TABLE footfall_events (
    device_id uuid NOT NULL,
    event_id uuid NOT NULL,
    store_id uuid NOT NULL,
    direction text NOT NULL CHECK (direction IN ('in','out')),
    counter_revision integer NOT NULL CHECK (counter_revision > 0),
    occurred_at timestamptz NOT NULL,
    business_date date NOT NULL,
    PRIMARY KEY (device_id, event_id),
    FOREIGN KEY (device_id, event_id) REFERENCES ingested_events,
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id)
);
CREATE INDEX footfall_store_time ON footfall_events (store_id, occurred_at);
CREATE INDEX footfall_device_time ON footfall_events (device_id, occurred_at);
CREATE TABLE footfall_coverage_minute (
    device_id uuid NOT NULL,
    minute_start_utc timestamptz NOT NULL,
    store_id uuid NOT NULL,
    business_date date NOT NULL,
    processed_seconds integer NOT NULL CHECK (processed_seconds BETWEEN 0 AND 60),
    expected_in integer NOT NULL CHECK (expected_in >= 0),
    expected_out integer NOT NULL CHECK (expected_out >= 0),
    content_hash text NOT NULL,
    PRIMARY KEY (device_id, minute_start_utc),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id),
    CHECK (minute_start_utc = date_trunc('minute', minute_start_utc, 'UTC'))
);
CREATE INDEX coverage_store_time ON footfall_coverage_minute (store_id, minute_start_utc);
CREATE TABLE footfall_adjustments (
    change_id uuid PRIMARY KEY,
    store_id uuid NOT NULL,
    business_date date NOT NULL,
    effective_at timestamptz NOT NULL,
    in_delta integer NOT NULL,
    out_delta integer NOT NULL,
    FOREIGN KEY (store_id, change_id) REFERENCES change_requests (store_id, id),
    CHECK (in_delta <> 0 OR out_delta <> 0)
);
CREATE INDEX adjustments_store_time ON footfall_adjustments (store_id, effective_at);

CREATE TABLE member_visits (
    store_id uuid NOT NULL,
    chain_id uuid NOT NULL,
    member_id uuid NOT NULL,
    business_date date NOT NULL,
    check_id uuid NOT NULL,
    verified_at timestamptz NOT NULL,
    PRIMARY KEY (store_id, member_id, business_date),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (store_id, check_id) REFERENCES member_checks (store_id, id)
);
CREATE INDEX visits_store_day ON member_visits (store_id, business_date);
CREATE TABLE orders (
    store_id uuid NOT NULL,
    pos_order_no text NOT NULL,
    business_date date NOT NULL,
    paid_at timestamptz NOT NULL,
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    amount_minor bigint NOT NULL CHECK (amount_minor > 0),
    refunded_minor bigint NOT NULL DEFAULT 0 CHECK (refunded_minor BETWEEN 0 AND amount_minor),
    chain_id uuid NOT NULL,
    member_id uuid,
    member_check_id uuid,
    change_id uuid,
    content_hash text NOT NULL,
    PRIMARY KEY (store_id, pos_order_no),
    CONSTRAINT orders_check_unique UNIQUE (member_check_id),
    CHECK ((member_id IS NULL) = (member_check_id IS NULL)),
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (chain_id, member_id) REFERENCES members (chain_id, id),
    FOREIGN KEY (store_id, member_check_id) REFERENCES member_checks (store_id, id),
    FOREIGN KEY (store_id, change_id) REFERENCES change_requests (store_id, id)
);
CREATE INDEX orders_store_day ON orders (store_id, business_date, paid_at);
CREATE TABLE refunds (
    store_id uuid NOT NULL,
    pos_refund_no text NOT NULL,
    pos_order_no text NOT NULL,
    business_date date NOT NULL,
    refunded_at timestamptz NOT NULL,
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    amount_minor bigint NOT NULL CHECK (amount_minor > 0),
    change_id uuid,
    content_hash text NOT NULL,
    PRIMARY KEY (store_id, pos_refund_no),
    FOREIGN KEY (store_id, pos_order_no) REFERENCES orders (store_id, pos_order_no),
    FOREIGN KEY (store_id, change_id) REFERENCES change_requests (store_id, id)
);
CREATE INDEX refunds_store_day ON refunds (store_id, business_date, refunded_at);
