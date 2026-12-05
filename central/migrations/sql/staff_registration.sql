DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM staff s WHERE NOT EXISTS
                   (SELECT 1 FROM staff_store_roles a WHERE a.staff_id = s.id)) THEN
        RAISE EXCEPTION 'Legacy staff accounts have no role assignment'
            USING HINT = 'List and resolve the unassigned accounts on a restored copy before upgrading.';
    END IF;
END $$;

ALTER TABLE staff ADD COLUMN position text;
UPDATE staff AS s SET position = a.role FROM staff_store_roles AS a WHERE a.staff_id = s.id;
ALTER TABLE staff ALTER COLUMN position SET NOT NULL;
ALTER TABLE staff ADD CONSTRAINT staff_position_valid
    CHECK (position IN ('employee', 'store_manager', 'regional_manager', 'headquarters'));
ALTER TABLE staff ADD CONSTRAINT staff_position_identity UNIQUE (id, position);
ALTER TABLE staff_store_roles ADD CONSTRAINT assignment_matches_position
    FOREIGN KEY (staff_id, role) REFERENCES staff (id, position);

CREATE FUNCTION ft_keep_staff_position() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.position IS DISTINCT FROM OLD.position THEN
        RAISE EXCEPTION 'Staff position is fixed after registration' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER staff_position_immutable BEFORE UPDATE ON staff
FOR EACH ROW EXECUTE FUNCTION ft_keep_staff_position();
REVOKE ALL ON FUNCTION ft_keep_staff_position() FROM PUBLIC;

CREATE TABLE staff_invitations (
    code_hash text PRIMARY KEY CHECK (code_hash ~ '^[0-9a-f]{64}$'),
    position text NOT NULL,
    chain_id uuid NOT NULL REFERENCES chains,
    store_id uuid,
    region_id uuid,
    member_service boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    revoked_at timestamptz,
    used_at timestamptz,
    used_by uuid UNIQUE,
    FOREIGN KEY (chain_id, store_id) REFERENCES stores (chain_id, id),
    FOREIGN KEY (chain_id, region_id) REFERENCES regions (chain_id, id),
    FOREIGN KEY (chain_id, used_by) REFERENCES staff (chain_id, id),
    CHECK ((used_at IS NULL) = (used_by IS NULL)),
    CHECK (NOT member_service OR position IN ('employee', 'store_manager')),
    CHECK (
        (position IN ('employee', 'store_manager') AND store_id IS NOT NULL AND region_id IS NULL)
        OR (position = 'regional_manager' AND store_id IS NULL AND region_id IS NOT NULL)
        OR (position = 'headquarters' AND store_id IS NULL AND region_id IS NULL)
    )
);
ALTER TABLE staff_invitations ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ft_register') THEN
        CREATE ROLE ft_register NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ft_register' AND
        (rolcanlogin OR rolinherit OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'Unsafe pre-existing role ft_register';
    END IF;
END
$$;
GRANT ft_register TO ft_api;
GRANT USAGE ON SCHEMA public TO ft_register;

CREATE FUNCTION ft_register_staff(account_id uuid, invitation_hash text, new_username text,
                                 new_password_hash text, chosen_position text)
RETURNS text LANGUAGE plpgsql STRICT SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    invitation public.staff_invitations%ROWTYPE;
BEGIN
    IF new_username !~ '^[a-z0-9][a-z0-9._-]{2,39}$'
        OR new_password_hash !~ '^[0-9a-f]{32}[$][0-9a-f]{128}$' THEN
        RETURN 'invalid_request';
    END IF;
    SELECT * INTO invitation FROM public.staff_invitations
    WHERE code_hash = invitation_hash AND position = chosen_position AND used_at IS NULL
        AND revoked_at IS NULL AND expires_at > clock_timestamp()
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'registration_invitation_invalid';
    END IF;

    INSERT INTO public.staff (id, chain_id, username, password_hash, position, member_service)
    VALUES (account_id, invitation.chain_id, new_username, new_password_hash,
            invitation.position, invitation.member_service)
    ON CONFLICT (username) DO NOTHING;
    IF NOT FOUND THEN
        RETURN 'registration_username_taken';
    END IF;

    INSERT INTO public.staff_store_roles (staff_id, chain_id, role, store_id, region_id)
    VALUES (account_id, invitation.chain_id, invitation.position, invitation.store_id, invitation.region_id);
    UPDATE public.staff_invitations SET used_by = account_id, used_at = clock_timestamp()
    WHERE code_hash = invitation_hash;
    RETURN 'created';
END
$$;
REVOKE ALL ON FUNCTION ft_register_staff(uuid, text, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ft_register_staff(uuid, text, text, text, text) TO ft_register;
