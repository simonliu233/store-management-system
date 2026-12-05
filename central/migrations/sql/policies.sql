GRANT SELECT ON alembic_version, stores, regions, staff, staff_store_roles, devices, device_credentials TO ft_auth;
GRANT SELECT, INSERT ON staff_sessions TO ft_auth;
GRANT UPDATE (revoked_at) ON staff_sessions TO ft_auth;
GRANT SELECT, INSERT, UPDATE ON request_limits TO ft_auth;
GRANT INSERT ON work_grants TO ft_auth;

DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY[
        'devices','device_credentials','ingested_events','footfall_events','footfall_coverage_minute',
        'footfall_adjustments','member_visits','orders','refunds','change_requests','members',
        'face_consents','face_templates','face_match_sessions','member_checks','member_spend_totals',
        'member_access_audit'
    ]
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tab);
    END LOOP;
    FOREACH tab IN ARRAY ARRAY[
        'footfall_events','footfall_coverage_minute','footfall_adjustments','member_visits','orders','refunds'
    ]
    LOOP
        EXECUTE format('GRANT SELECT ON %I TO ft_reader, ft_change', tab);
        EXECUTE format('CREATE POLICY scoped_read ON %I FOR SELECT TO ft_reader, ft_change USING (public.ft_view(store_id, business_date))', tab);
    END LOOP;
END $$;

GRANT SELECT ON devices TO ft_reader, ft_ingest;
GRANT SELECT (device_id, active, can_count) ON device_credentials TO ft_reader;
GRANT UPDATE (camera_state, last_seen_at, last_processed_at, outbox_depth, clock_skew_seconds, version)
    ON devices TO ft_ingest;
CREATE POLICY devices_auth ON devices FOR SELECT TO ft_auth USING (true);
CREATE POLICY devices_read ON devices FOR SELECT TO ft_reader USING (public.ft_view(store_id, NULL));
CREATE POLICY credentials_auth ON device_credentials FOR SELECT TO ft_auth USING (true);
CREATE POLICY credentials_read ON device_credentials FOR SELECT TO ft_reader
    USING (EXISTS (SELECT FROM public.devices d WHERE d.id = device_id));
CREATE POLICY devices_ingest_read ON devices FOR SELECT TO ft_ingest
    USING (id = public.ft_id('device_id') AND public.ft_device(store_id));
CREATE POLICY devices_ingest_update ON devices FOR UPDATE TO ft_ingest
    USING (id = public.ft_id('device_id') AND public.ft_device(store_id))
    WITH CHECK (id = public.ft_id('device_id') AND public.ft_device(store_id));

GRANT SELECT ON change_requests TO ft_reader, ft_change;
GRANT INSERT ON change_requests TO ft_change;
GRANT UPDATE (status, reviewed_by, reviewed_at, review_note) ON change_requests TO ft_change;
CREATE POLICY changes_read ON change_requests FOR SELECT TO ft_reader USING (
    public.ft_view(store_id, business_date)
    AND (submitted_by = public.ft_id('staff_id') OR public.ft_review(store_id, submitted_by, submitted_role)
        OR public.ft_staff_role(store_id) = 'headquarters')
);
CREATE POLICY changes_work ON change_requests FOR SELECT TO ft_change USING (
    store_id = public.ft_id('store_id') AND
    (submitted_by = public.ft_id('staff_id') OR public.ft_review(store_id, submitted_by, submitted_role))
);
CREATE POLICY changes_submit ON change_requests FOR INSERT TO ft_change WITH CHECK (
    status = 'pending' AND business_date = public.ft_business_date(store_id, effective_at)
    AND public.ft_submit(store_id, submitted_by, submitted_role, effective_at, submitted_at)
);
CREATE POLICY changes_review ON change_requests FOR UPDATE TO ft_change
    USING (status = 'pending' AND public.ft_review(store_id, submitted_by, submitted_role))
    WITH CHECK (status IN ('approved','rejected') AND reviewed_by = public.ft_id('staff_id')
        AND reviewed_at = transaction_timestamp() AND public.ft_review(store_id, submitted_by, submitted_role));

GRANT SELECT, INSERT ON ingested_events, footfall_events, footfall_coverage_minute, member_visits TO ft_ingest;
CREATE POLICY ingested_event_source ON ingested_events FOR ALL TO ft_ingest
    USING (device_id = public.ft_id('device_id') AND public.ft_device(store_id))
    WITH CHECK (device_id = public.ft_id('device_id') AND public.ft_device(store_id));
CREATE POLICY footfall_source ON footfall_events FOR ALL TO ft_ingest
    USING (device_id = public.ft_id('device_id') AND public.ft_device(store_id,'counter'))
    WITH CHECK (device_id = public.ft_id('device_id') AND public.ft_device(store_id,'counter')
        AND business_date = public.ft_business_date(store_id, occurred_at));
CREATE POLICY coverage_source ON footfall_coverage_minute FOR ALL TO ft_ingest
    USING (device_id = public.ft_id('device_id') AND public.ft_device(store_id,'counter'))
    WITH CHECK (device_id = public.ft_id('device_id') AND public.ft_device(store_id,'counter')
        AND business_date = public.ft_business_date(store_id, minute_start_utc));
CREATE POLICY visit_source ON member_visits FOR ALL TO ft_ingest
    USING (public.ft_device(store_id,'member'))
    WITH CHECK (public.ft_device(store_id,'member') AND business_date = public.ft_business_date(store_id, verified_at)
        AND EXISTS (SELECT FROM public.ft_check(check_id, store_id, verified_at, false) c
            WHERE c.member_id = member_visits.member_id AND c.chain_id = member_visits.chain_id));

GRANT SELECT, INSERT ON members TO ft_members;
GRANT UPDATE (active) ON members TO ft_members;
GRANT SELECT, INSERT ON face_consents, member_checks, face_match_sessions TO ft_members;
GRANT UPDATE (revoked_at) ON face_consents TO ft_members;
GRANT UPDATE (used_at) ON face_match_sessions TO ft_members;
GRANT DELETE ON face_match_sessions TO ft_members;
GRANT SELECT, INSERT, DELETE ON face_templates TO ft_members;
GRANT SELECT ON member_spend_totals TO ft_members;
GRANT INSERT ON member_access_audit TO ft_members;
GRANT SELECT ON member_access_audit TO ft_reader;
GRANT USAGE ON SEQUENCE member_access_audit_id_seq TO ft_members;

CREATE POLICY members_chain ON members FOR ALL TO ft_members
    USING (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')))
    WITH CHECK (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')));
CREATE POLICY consent_chain ON face_consents FOR ALL TO ft_members
    USING (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')))
    WITH CHECK (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')));
CREATE POLICY template_chain ON face_templates FOR ALL TO ft_members
    USING (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')))
    WITH CHECK (chain_id = public.ft_id('chain_id') AND public.ft_member_store(public.ft_id('store_id')));
CREATE POLICY match_context ON face_match_sessions FOR ALL TO ft_members USING (
    chain_id = public.ft_id('chain_id') AND device_id = public.ft_id('device_id')
    AND staff_id = public.ft_id('staff_id') AND session_hash = public.ft_setting('session_hash')
    AND public.ft_member_store(store_id)
) WITH CHECK (
    chain_id = public.ft_id('chain_id') AND device_id = public.ft_id('device_id')
    AND staff_id = public.ft_id('staff_id') AND session_hash = public.ft_setting('session_hash')
    AND public.ft_member_store(store_id)
);
CREATE POLICY check_context ON member_checks FOR ALL TO ft_members USING (
    chain_id = public.ft_id('chain_id') AND device_id = public.ft_id('device_id')
    AND staff_id = public.ft_id('staff_id') AND session_hash = public.ft_setting('session_hash')
    AND public.ft_member_store(store_id)
) WITH CHECK (
    chain_id = public.ft_id('chain_id') AND device_id = public.ft_id('device_id')
    AND staff_id = public.ft_id('staff_id') AND session_hash = public.ft_setting('session_hash')
    AND public.ft_member_store(store_id)
);
CREATE POLICY audit_record ON member_access_audit FOR INSERT TO ft_members WITH CHECK (
    chain_id = public.ft_id('chain_id') AND public.ft_member_store(store_id)
    AND device_id = public.ft_id('device_id') AND staff_id = public.ft_id('staff_id')
);
CREATE POLICY audit_read ON member_access_audit FOR SELECT TO ft_reader USING (public.ft_audit_access(chain_id));
CREATE POLICY summary_read ON member_spend_totals FOR SELECT TO ft_members USING (
    chain_id = public.ft_id('chain_id') AND member_id = public.ft_id('member_id') AND EXISTS (
        SELECT FROM public.member_checks c
        LEFT JOIN public.face_consents f ON (f.member_id, f.revision) = (c.member_id, c.consent_revision)
        WHERE c.id = public.ft_id('check_id') AND c.member_id = member_spend_totals.member_id
          AND c.expires_at > transaction_timestamp() AND (c.source = 'code' OR f.revoked_at IS NULL)
    )
);
