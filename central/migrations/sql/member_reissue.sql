-- Only the function owner can read or write these retry receipts.
CREATE TABLE member_code_reissues (
    request_id uuid PRIMARY KEY,
    member_id uuid NOT NULL REFERENCES members,
    store_id uuid NOT NULL,
    device_id uuid NOT NULL,
    staff_id uuid NOT NULL REFERENCES staff,
    issued_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (store_id, device_id) REFERENCES devices (store_id, id)
);

CREATE FUNCTION ft_reissue_member_code(req uuid, number text, verified_name text, last4 text, hashes text[])
RETURNS TABLE (member_id uuid, key_index integer, replay boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    sid uuid := public.ft_id('store_id');
    did uuid := public.ft_id('device_id');
    actor uuid := public.ft_id('staff_id');
    target public.members%ROWTYPE;
    prior public.member_code_reissues%ROWTYPE;
BEGIN
    IF public.ft_member_store(sid) IS NOT TRUE OR public.ft_staff_role(sid) IS DISTINCT FROM 'store_manager'
       OR hashes[1] IS NULL THEN RETURN; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('code-reissue:' || req::text, 0));
    SELECT * INTO target FROM public.members m WHERE m.chain_id = public.ft_id('chain_id')
       AND m.member_no = number AND m.display_name = verified_name AND m.phone_last4 = last4 AND m.active
       FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT * INTO prior FROM public.member_code_reissues r WHERE r.request_id = req;
    IF FOUND THEN
        IF (prior.store_id, prior.device_id, prior.staff_id, prior.member_id) = (sid, did, actor, target.id)
           AND prior.issued_at > now() - interval '15 minutes' AND target.code_hash = ANY(hashes) THEN
            RETURN QUERY SELECT target.id, array_position(hashes, target.code_hash), true;
        END IF;
        RETURN;
    END IF;
    INSERT INTO public.member_code_reissues(request_id,member_id,store_id,device_id,staff_id)
        VALUES (req,target.id,sid,did,actor);
    UPDATE public.members SET code_hash = hashes[1] WHERE id = target.id;
    RETURN QUERY SELECT target.id, 1, false;
END
$$;
REVOKE ALL ON FUNCTION ft_reissue_member_code(uuid,text,text,text,text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ft_reissue_member_code(uuid,text,text,text,text[]) TO ft_members;
