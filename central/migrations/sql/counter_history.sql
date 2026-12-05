CREATE TABLE counter_history (
    device_id uuid NOT NULL,
    store_id uuid NOT NULL,
    effective_minute timestamptz NOT NULL,
    counting boolean NOT NULL,
    PRIMARY KEY (device_id, effective_minute),
    FOREIGN KEY (store_id, device_id) REFERENCES devices(store_id, id)
);
CREATE INDEX counter_history_store ON counter_history(store_id, device_id, effective_minute);
-- Registration and the current credential are the only configuration evidence on upgrade.
INSERT INTO counter_history
SELECT d.id, d.store_id, date_trunc('minute', d.registered_at), k.active AND k.can_count
FROM devices d JOIN device_credentials k ON k.device_id=d.id;

CREATE FUNCTION record_counter_state() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    device uuid;
    enabled boolean;
    at_minute timestamptz := date_trunc('minute', statement_timestamp());
BEGIN
    IF TG_OP = 'DELETE' THEN
        device := OLD.device_id;
        enabled := false;
    ELSE
        device := NEW.device_id;
        enabled := NEW.active AND NEW.can_count;
        IF TG_OP = 'UPDATE' AND (OLD.active AND OLD.can_count) = enabled THEN
            RETURN NULL;
        END IF;
    END IF;
    INSERT INTO counter_history (device_id, store_id, effective_minute, counting)
        SELECT id, store_id, at_minute, enabled FROM devices WHERE id=device
        ON CONFLICT (device_id, effective_minute) DO UPDATE SET counting=excluded.counting;
    RETURN NULL;
END $$;
CREATE TRIGGER record_counter_state AFTER INSERT OR UPDATE OF active, can_count OR DELETE
ON device_credentials FOR EACH ROW EXECUTE FUNCTION record_counter_state();

ALTER TABLE counter_history ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON counter_history TO ft_reader, ft_summary_worker;
CREATE POLICY counter_history_read ON counter_history FOR SELECT TO ft_reader
    USING (public.ft_view(store_id, NULL));
CREATE POLICY counter_history_summary ON counter_history FOR SELECT TO ft_summary_worker
    USING (store_id=public.ft_id('store_id'));
