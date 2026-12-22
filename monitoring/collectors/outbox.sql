-- Only aggregate delivery state, never read event bodies, employee IDs or addresses.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '3s';
SET LOCAL lock_timeout = '500ms';
SET LOCAL TIME ZONE 'Asia/Seoul';

\if :notification
    SELECT count(*) FROM public.notification_deliveries
     WHERE channel = 'INAPP' AND delivery_status = 'FAILED';
\else
    -- Prefer the explicit read-only adapter if a sender uses another schema.
    SELECT coalesce(to_regclass('public.erp_outbox_monitor'),
                    to_regclass('public.notification_outbox')) IS NOT NULL AS ready,
           to_regclass('public.erp_outbox_monitor') IS NOT NULL AS adapter,
           EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                    WHERE c.relnamespace = 'public'::regnamespace
                      AND c.relkind IN ('r','p','v','m') AND c.relname LIKE '%outbox%') AS other
    \gset
    \if :ready
        \if :adapter
            \set source erp_outbox_monitor
        \else
            \set source notification_outbox
        \endif
        -- A nonzero last column rejects unknown state or missing timestamps.
        WITH events AS (
            SELECT upper(status::text) AS state, created_at::timestamptz AS created,
                   attempt_count AS attempts
              FROM public.:"source"
        ), classified AS (
            SELECT *, state IN ('PENDING','PROCESSING','RETRY','RETRYING') AS pending
              FROM events
        )
        SELECT count(*) FILTER (WHERE pending),
               greatest(0, floor(extract(epoch FROM now() - min(created) FILTER (WHERE pending))))::bigint,
               count(*) FILTER (WHERE state IN ('RETRY','RETRYING') OR (state='PENDING' AND attempts > 0)),
               count(*) FILTER (WHERE state IN ('FAILED','DEAD','DEAD_LETTER')),
               count(*) FILTER (WHERE state IS NULL OR NOT (pending OR state IN
                   ('SENT','PUBLISHED','SUCCEEDED','FAILED','DEAD','DEAD_LETTER'))
                   OR (pending AND (created IS NULL OR attempts IS NULL OR attempts < 0)))
          FROM classified;
    \elif :other
        SELECT 'unsupported';
    \else
        SELECT 'unconfigured';
    \endif
\endif
COMMIT;
