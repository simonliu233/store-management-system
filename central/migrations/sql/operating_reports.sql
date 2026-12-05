DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ft_summary_worker', 'ft_attendance']
    LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', role_name);
        END IF;
        IF EXISTS (
            SELECT FROM pg_roles WHERE rolname = role_name
            AND (rolcanlogin OR rolsuper OR rolinherit OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        ) THEN
            RAISE EXCEPTION 'Unsafe pre-existing role %', role_name;
        END IF;
    END LOOP;
END $$;

GRANT ft_summary_worker, ft_attendance TO ft_api;
GRANT USAGE ON SCHEMA public TO ft_summary_worker, ft_attendance;
GRANT EXECUTE ON FUNCTION ft_staff_role(uuid, uuid), ft_business_date(uuid, timestamptz) TO ft_attendance;

CREATE TABLE operating_report_start (
    store_id uuid PRIMARY KEY REFERENCES stores,
    starts_on date NOT NULL
);
INSERT INTO operating_report_start (store_id, starts_on)
    SELECT id, public.ft_business_date(id, now()) FROM stores;

CREATE TABLE operating_reports (
    id uuid PRIMARY KEY,
    store_id uuid NOT NULL REFERENCES stores,
    cadence text NOT NULL CHECK (cadence IN ('daily', 'monthly')),
    phase text NOT NULL CHECK (phase IN ('snapshot', 'final')),
    period_start date NOT NULL,
    period_end date NOT NULL,
    cutoff_at timestamptz NOT NULL,
    generated_at timestamptz NOT NULL DEFAULT now(),
    facts jsonb NOT NULL CHECK (jsonb_typeof(facts) = 'object'),
    UNIQUE (store_id, id),
    UNIQUE (store_id, cadence, period_start, phase),
    CHECK ((cadence = 'daily' AND period_end = period_start + 1)
        OR (cadence = 'monthly' AND extract(day FROM period_start) = 1
            AND period_end = (period_start + interval '1 month')::date))
);

CREATE TABLE operating_report_insights (
    report_id uuid PRIMARY KEY,
    store_id uuid NOT NULL,
    model text NOT NULL,
    analysis jsonb NOT NULL CHECK (jsonb_typeof(analysis) = 'object'),
    generated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (store_id, report_id) REFERENCES operating_reports (store_id, id)
);

CREATE TABLE operating_analysis_retry (
    report_id uuid PRIMARY KEY,
    store_id uuid NOT NULL,
    attempts integer NOT NULL CHECK (attempts > 0),
    retry_after timestamptz NOT NULL,
    FOREIGN KEY (store_id, report_id) REFERENCES operating_reports (store_id, id)
);

CREATE TABLE staff_attendance (
    store_id uuid NOT NULL REFERENCES stores,
    staff_id uuid NOT NULL REFERENCES staff,
    device_id uuid NOT NULL,
    business_date date NOT NULL,
    checked_in_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, staff_id, business_date),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id)
);
CREATE INDEX attendance_store_date ON staff_attendance (store_id, business_date);

CREATE TABLE merchandise_returns (
    store_id uuid NOT NULL,
    pos_return_no text NOT NULL,
    pos_order_no text NOT NULL,
    business_date date NOT NULL,
    received_at timestamptz NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 100000),
    content_hash text NOT NULL,
    change_id uuid NOT NULL,
    PRIMARY KEY (store_id, pos_return_no),
    FOREIGN KEY (store_id, pos_order_no) REFERENCES orders (store_id, pos_order_no),
    FOREIGN KEY (store_id, change_id) REFERENCES change_requests (store_id, id)
);
CREATE INDEX returns_store_date ON merchandise_returns (store_id, business_date);

ALTER TABLE change_requests DROP CONSTRAINT change_requests_kind_check;
ALTER TABLE change_requests ADD CONSTRAINT change_requests_kind_check
    CHECK (kind IN ('footfall.adjust', 'pos.order_paid', 'pos.refund_issued', 'pos.return_recorded'));

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'operating_report_start','operating_reports','operating_report_insights','operating_analysis_retry','staff_attendance','merchandise_returns'
    ]
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', table_name);
    END LOOP;
    FOREACH table_name IN ARRAY ARRAY[
        'operating_report_start','operating_reports','operating_report_insights'
    ]
    LOOP
        EXECUTE format('GRANT SELECT, INSERT ON %I TO ft_summary_worker', table_name);
        EXECUTE format('CREATE POLICY summary_service_read ON %I FOR SELECT TO ft_summary_worker USING (store_id = public.ft_id(''store_id''))', table_name);
        EXECUTE format('CREATE POLICY summary_service_insert ON %I FOR INSERT TO ft_summary_worker WITH CHECK (store_id = public.ft_id(''store_id''))', table_name);
    END LOOP;
    FOREACH table_name IN ARRAY ARRAY[
        'operating_reports','operating_report_insights'
    ]
    LOOP
        EXECUTE format('GRANT SELECT ON %I TO ft_reader', table_name);
        EXECUTE format('CREATE POLICY summary_management_read ON %I FOR SELECT TO ft_reader USING (store_id = public.ft_id(''store_id'') AND public.ft_staff_role(store_id) IN (''store_manager'',''regional_manager''))', table_name);
    END LOOP;
    FOREACH table_name IN ARRAY ARRAY[
        'footfall_events','footfall_coverage_minute','footfall_adjustments',
        'devices','orders','refunds','staff_attendance','merchandise_returns'
    ]
    LOOP
        EXECUTE format('CREATE POLICY summary_source_read ON %I FOR SELECT TO ft_summary_worker USING (store_id = public.ft_id(''store_id''))', table_name);
    END LOOP;
END $$;

GRANT SELECT, INSERT ON operating_analysis_retry TO ft_summary_worker;
GRANT UPDATE (attempts, retry_after) ON operating_analysis_retry TO ft_summary_worker;
CREATE POLICY analysis_retry_scope ON operating_analysis_retry FOR ALL TO ft_summary_worker
    USING (store_id = public.ft_id('store_id')) WITH CHECK (store_id = public.ft_id('store_id'));

GRANT SELECT (store_id, device_id, occurred_at, direction) ON footfall_events TO ft_summary_worker;
GRANT SELECT (store_id, device_id, minute_start_utc, processed_seconds, expected_in, expected_out)
    ON footfall_coverage_minute TO ft_summary_worker;
GRANT SELECT (store_id, effective_at, in_delta, out_delta) ON footfall_adjustments TO ft_summary_worker;
GRANT SELECT (id, store_id) ON devices TO ft_summary_worker;
GRANT SELECT (device_id, active, can_count) ON device_credentials TO ft_summary_worker;
CREATE POLICY summary_credentials_read ON device_credentials FOR SELECT TO ft_summary_worker
    USING (EXISTS (SELECT FROM public.devices d WHERE d.id = device_id));

GRANT SELECT (store_id, business_date, currency, paid_at, amount_minor) ON orders TO ft_summary_worker;
GRANT SELECT (store_id, business_date, currency, refunded_at, amount_minor) ON refunds TO ft_summary_worker;
GRANT SELECT (store_id, business_date, received_at, quantity) ON merchandise_returns TO ft_summary_worker;
GRANT SELECT (id, username) ON staff TO ft_summary_worker;
GRANT SELECT ON staff_attendance TO ft_summary_worker;

GRANT SELECT, INSERT ON staff_attendance TO ft_attendance;
CREATE POLICY attendance_own_read ON staff_attendance FOR SELECT TO ft_attendance
    USING (store_id = public.ft_id('store_id') AND staff_id = public.ft_id('staff_id')
        AND public.ft_staff_role(store_id) IN ('employee', 'store_manager')
        AND business_date = public.ft_business_date(store_id, now()));
CREATE POLICY attendance_own_insert ON staff_attendance FOR INSERT TO ft_attendance
    WITH CHECK (store_id = public.ft_id('store_id') AND staff_id = public.ft_id('staff_id')
        AND public.ft_staff_role(store_id) IN ('employee', 'store_manager')
        AND device_id = public.ft_id('device_id') AND public.ft_device(store_id, 'member')
        AND checked_in_at = now() AND business_date = public.ft_business_date(store_id, now()));

GRANT SELECT, INSERT ON merchandise_returns TO ft_change;
CREATE POLICY returns_change_read ON merchandise_returns FOR SELECT TO ft_change
    USING (public.ft_view(store_id, business_date));
CREATE POLICY returns_approved ON merchandise_returns FOR INSERT TO ft_change
    WITH CHECK (public.ft_approved_values(store_id, change_id, 'pos.return_recorded', received_at,
        jsonb_build_object('pos_order_no', pos_order_no, 'pos_return_no', pos_return_no,
                           'quantity', quantity))
        AND business_date = public.ft_business_date(store_id, received_at));
