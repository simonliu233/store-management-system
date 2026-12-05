CREATE FUNCTION ft_approved_values(sid uuid, approval_id uuid, operation text, effective timestamptz, values_seen jsonb)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT public.ft_apply(sid, approval_id, operation) AND EXISTS (
        SELECT FROM public.change_requests x
        WHERE x.store_id = sid AND x.id = approval_id AND x.effective_at = effective AND x.payload = values_seen
    )
$$;

CREATE FUNCTION ft_recorded_refund(sid uuid, order_no text, recorded_total bigint)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT recorded_total = coalesce(sum(r.amount_minor), 0)
    FROM public.refunds r WHERE r.store_id = sid AND r.pos_order_no = order_no
$$;

REVOKE EXECUTE ON FUNCTION ft_approved_values(uuid, uuid, text, timestamptz, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ft_approved_values(uuid, uuid, text, timestamptz, jsonb) TO ft_change;
REVOKE EXECUTE ON FUNCTION ft_recorded_refund(uuid, text, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ft_recorded_refund(uuid, text, bigint) TO ft_change, ft_ingest;

ALTER POLICY order_approved ON orders WITH CHECK (
    public.ft_approved_values(store_id, change_id, 'pos.order_paid', paid_at,
        jsonb_build_object('pos_order_no', pos_order_no, 'currency', currency,
                           'amount_minor', amount_minor, 'member_check_id', member_check_id))
    AND business_date = public.ft_business_date(store_id, paid_at)
);
ALTER POLICY refund_approved ON refunds WITH CHECK (
    public.ft_approved_values(store_id, change_id, 'pos.refund_issued', refunded_at,
        jsonb_build_object('pos_order_no', pos_order_no, 'pos_refund_no', pos_refund_no,
                           'currency', currency, 'amount_minor', amount_minor))
    AND business_date = public.ft_business_date(store_id, refunded_at)
);
ALTER POLICY count_approved ON footfall_adjustments WITH CHECK (
    public.ft_approved_values(store_id, change_id, 'footfall.adjust', effective_at,
        jsonb_build_object('in_delta', in_delta, 'out_delta', out_delta))
    AND business_date = public.ft_business_date(store_id, effective_at)
);
ALTER POLICY order_refund_state ON orders WITH CHECK (
    public.ft_device(store_id,'pos') AND public.ft_recorded_refund(store_id, pos_order_no, refunded_minor)
);
ALTER POLICY order_approved_refund_state ON orders WITH CHECK (
    public.ft_apply(store_id, public.ft_id('change_id'), 'pos.refund_issued', pos_order_no)
    AND public.ft_recorded_refund(store_id, pos_order_no, refunded_minor)
);

REVOKE EXECUTE ON FUNCTION ft_staff_role(uuid, uuid), ft_business_date(uuid, timestamptz),
    ft_verified_grant(uuid, timestamptz), ft_check(uuid, uuid, timestamptz, boolean, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ft_staff_role(uuid, uuid), ft_business_date(uuid, timestamptz)
    TO ft_reader, ft_change, ft_ingest;
GRANT EXECUTE ON FUNCTION ft_verified_grant(uuid, timestamptz), ft_check(uuid, uuid, timestamptz, boolean, uuid)
    TO ft_ingest, ft_change;
