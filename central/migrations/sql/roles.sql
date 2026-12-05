REVOKE CREATE ON SCHEMA public FROM PUBLIC;

DO $$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['ft_api','ft_auth','ft_reader','ft_ingest','ft_members','ft_change']
    LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', role_name);
        END IF;
        IF EXISTS (
            SELECT FROM pg_roles WHERE rolname = role_name AND
            (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit
             OR (rolcanlogin AND role_name <> 'ft_api'))
        ) THEN
            RAISE EXCEPTION 'Unsafe pre-existing role %', role_name;
        END IF;
    END LOOP;
END $$;

GRANT ft_auth, ft_reader, ft_ingest, ft_members, ft_change TO ft_api;
GRANT USAGE ON SCHEMA public TO ft_auth, ft_reader, ft_ingest, ft_members, ft_change;

CREATE FUNCTION ft_setting(name text) RETURNS text
LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
RETURN NULLIF(current_setting('facetech.' || name, true), '');

CREATE FUNCTION ft_id(name text) RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
RETURN public.ft_setting(name)::uuid;

CREATE FUNCTION ft_staff_role(sid uuid, actor uuid DEFAULT public.ft_id('staff_id'))
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT a.role
    FROM public.staff_store_roles a
    JOIN public.staff u ON u.id = a.staff_id AND u.active
    JOIN public.stores s ON s.id = sid AND s.chain_id = a.chain_id
    WHERE a.staff_id = actor AND
          (a.store_id = s.id OR a.region_id = s.region_id OR a.role = 'headquarters')
$$;

CREATE FUNCTION ft_business_date(sid uuid, at_time timestamptz)
RETURNS date LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT (at_time AT TIME ZONE s.timezone)::date FROM public.stores s WHERE s.id = sid
$$;

CREATE FUNCTION ft_view(sid uuid, day date) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
RETURN sid = public.ft_id('store_id') AND
    CASE public.ft_staff_role(sid)
        WHEN 'employee' THEN day IS NULL OR day = public.ft_business_date(sid, transaction_timestamp())
        WHEN 'store_manager' THEN true
        WHEN 'regional_manager' THEN true
        WHEN 'headquarters' THEN true
        ELSE false
    END;

CREATE FUNCTION ft_device(sid uuid, capability text DEFAULT NULL)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT sid = public.ft_id('store_id') AND EXISTS (
        SELECT FROM public.devices d JOIN public.device_credentials k ON k.device_id = d.id
        WHERE d.store_id = sid AND d.id = public.ft_id('device_id') AND k.active
          AND CASE capability WHEN 'counter' THEN k.can_count WHEN 'member' THEN k.can_member
              WHEN 'pos' THEN k.can_pos ELSE capability IS NULL END
    )
$$;

CREATE FUNCTION ft_verified_grant(gid uuid, at_time timestamptz)
RETURNS TABLE (staff_id uuid, role text) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT g.staff_id, g.role
    FROM public.work_grants g
    JOIN public.staff_sessions s ON s.token_hash = g.session_hash AND s.staff_id = g.staff_id
    WHERE g.id = gid AND g.device_id = public.ft_id('device_id') AND public.ft_device(g.store_id, 'member')
      AND at_time BETWEEN g.issued_at AND g.expires_at
      AND at_time <= s.expires_at AND (s.revoked_at IS NULL OR at_time < s.revoked_at)
      AND g.role = public.ft_staff_role(g.store_id, g.staff_id)
$$;

CREATE FUNCTION ft_submit(sid uuid, author uuid, author_role text, effective timestamptz, submitted timestamptz)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
RETURN sid = public.ft_id('store_id') AND author = public.ft_id('staff_id')
    AND author_role = public.ft_staff_role(sid) AND author_role IN ('employee','store_manager')
    AND effective <= submitted AND submitted <= transaction_timestamp()
    AND (author_role <> 'employee' OR public.ft_business_date(sid, effective) = public.ft_business_date(sid, submitted))
    AND (submitted = transaction_timestamp() OR EXISTS (
        SELECT FROM public.ft_verified_grant(public.ft_id('grant_id'), submitted) g
        WHERE g.staff_id = author AND g.role = author_role
    ));

CREATE FUNCTION ft_review(sid uuid, author uuid, author_role text) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp
RETURN sid = public.ft_id('store_id') AND author <> public.ft_id('staff_id') AND
    public.ft_staff_role(sid) = CASE author_role
        WHEN 'employee' THEN 'store_manager' WHEN 'store_manager' THEN 'regional_manager' END;

CREATE FUNCTION ft_apply(sid uuid, change uuid, operation text, order_no text DEFAULT NULL)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT change = public.ft_id('change_id') AND EXISTS (
        SELECT FROM public.change_requests x
        WHERE x.id = change AND x.store_id = sid AND x.kind = operation
          AND (order_no IS NULL OR x.payload->>'pos_order_no' = order_no)
          AND x.status = 'approved' AND x.reviewed_at = transaction_timestamp()
          AND x.reviewed_by = public.ft_id('staff_id')
          AND public.ft_review(sid, x.submitted_by, x.submitted_role)
          AND public.ft_staff_role(sid, x.submitted_by) = x.submitted_role
    )
$$;

CREATE FUNCTION ft_member_store(sid uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT public.ft_device(sid, 'member') AND public.ft_staff_role(sid) IN ('employee','store_manager')
        AND EXISTS (
            SELECT FROM public.staff u
            WHERE u.id = public.ft_id('staff_id') AND u.chain_id = public.ft_id('chain_id') AND u.member_service
        )
$$;

CREATE FUNCTION ft_check(chid uuid, sid uuid, at_time timestamptz, purchase boolean, actor uuid DEFAULT NULL)
RETURNS TABLE (member_id uuid, chain_id uuid, verified_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT c.member_id, c.chain_id, c.verified_at
    FROM public.member_checks c
    LEFT JOIN public.face_consents f ON (f.member_id, f.revision) = (c.member_id, c.consent_revision)
    WHERE c.id = chid AND c.store_id = sid AND sid = public.ft_id('store_id')
      AND c.device_id = public.ft_id('device_id')
      AND c.verified_at <= at_time AND at_time <= c.expires_at
      AND (c.source = 'code' OR f.revoked_at IS NULL OR at_time < f.revoked_at)
      AND CASE WHEN actor IS NULL THEN public.ft_device(sid, CASE WHEN purchase THEN 'pos' ELSE 'member' END)
               ELSE purchase AND c.staff_id = actor AND public.ft_device(sid, 'member') END
$$;

CREATE FUNCTION ft_audit_access(cid uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT cid = public.ft_id('chain_id') AND EXISTS (
        SELECT FROM public.staff u JOIN public.staff_store_roles a ON a.staff_id = u.id
        WHERE u.id = public.ft_id('staff_id') AND u.chain_id = cid AND u.active AND u.member_audit
          AND a.role = 'headquarters'
    )
$$;
