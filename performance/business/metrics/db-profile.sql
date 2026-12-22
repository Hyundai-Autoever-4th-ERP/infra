-- Private benchmark DB only. Omit literals, query text and identifiers of users.
SELECT d.datname, s.queryid, s.calls, round(s.total_exec_time::numeric, 3),
       round(s.mean_exec_time::numeric, 3), round(s.max_exec_time::numeric, 3),
       s.rows, s.shared_blks_read, s.shared_blks_hit,
       CASE WHEN s.query ILIKE '%count(%from items%' THEN 'item_count'
            WHEN s.query ILIKE '%from items%order by sku%' THEN 'item_page'
            ELSE 'other' END
FROM pg_stat_statements s JOIN pg_database d ON d.oid = s.dbid
WHERE d.datname LIKE '%\_db' AND s.calls > 0
ORDER BY s.total_exec_time DESC;
