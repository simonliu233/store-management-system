GRANT SELECT, INSERT ON orders, refunds TO ft_ingest;
GRANT INSERT ON orders, refunds, footfall_adjustments TO ft_change;
GRANT UPDATE (refunded_minor) ON orders TO ft_ingest, ft_change;
GRANT SELECT, INSERT, UPDATE ON member_spend_totals TO ft_ingest, ft_change;

CREATE POLICY pos_order_read ON orders FOR SELECT TO ft_ingest USING (public.ft_device(store_id,'pos'));
CREATE POLICY pos_refund_read ON refunds FOR SELECT TO ft_ingest USING (public.ft_device(store_id,'pos'));
CREATE POLICY order_submit ON orders FOR INSERT TO ft_ingest
    WITH CHECK (public.ft_device(store_id,'pos') AND change_id IS NULL
        AND business_date = public.ft_business_date(store_id, paid_at));
CREATE POLICY refund_submit ON refunds FOR INSERT TO ft_ingest
    WITH CHECK (public.ft_device(store_id,'pos') AND change_id IS NULL
        AND business_date = public.ft_business_date(store_id, refunded_at));
CREATE POLICY order_refund_state ON orders FOR UPDATE TO ft_ingest
    USING (public.ft_device(store_id,'pos')) WITH CHECK (public.ft_device(store_id,'pos'));

CREATE POLICY order_approved ON orders FOR INSERT TO ft_change
    WITH CHECK (public.ft_apply(store_id, change_id, 'pos.order_paid', pos_order_no)
        AND business_date = public.ft_business_date(store_id, paid_at));
CREATE POLICY refund_approved ON refunds FOR INSERT TO ft_change
    WITH CHECK (public.ft_apply(store_id, change_id, 'pos.refund_issued', pos_order_no)
        AND business_date = public.ft_business_date(store_id, refunded_at));
CREATE POLICY order_approved_refund_state ON orders FOR UPDATE TO ft_change
    USING (public.ft_apply(store_id, public.ft_id('change_id'), 'pos.refund_issued', pos_order_no))
    WITH CHECK (public.ft_apply(store_id, public.ft_id('change_id'), 'pos.refund_issued', pos_order_no));
CREATE POLICY count_approved ON footfall_adjustments FOR INSERT TO ft_change
    WITH CHECK (public.ft_apply(store_id, change_id, 'footfall.adjust')
        AND business_date = public.ft_business_date(store_id, effective_at));

CREATE POLICY total_pos ON member_spend_totals FOR ALL TO ft_ingest
    USING (public.ft_device(public.ft_id('store_id'),'pos') AND chain_id = public.ft_id('chain_id')
        AND member_id = public.ft_id('member_id'))
    WITH CHECK (public.ft_device(public.ft_id('store_id'),'pos') AND chain_id = public.ft_id('chain_id')
        AND member_id = public.ft_id('member_id'));
CREATE POLICY total_approved ON member_spend_totals FOR ALL TO ft_change
    USING (chain_id = public.ft_id('chain_id') AND member_id = public.ft_id('member_id') AND
        (public.ft_apply(public.ft_id('store_id'), public.ft_id('change_id'), 'pos.order_paid')
        OR public.ft_apply(public.ft_id('store_id'), public.ft_id('change_id'), 'pos.refund_issued')))
    WITH CHECK (chain_id = public.ft_id('chain_id') AND member_id = public.ft_id('member_id') AND
        (public.ft_apply(public.ft_id('store_id'), public.ft_id('change_id'), 'pos.order_paid')
        OR public.ft_apply(public.ft_id('store_id'), public.ft_id('change_id'), 'pos.refund_issued')));
