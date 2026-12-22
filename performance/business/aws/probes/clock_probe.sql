-- Run at the same time on both isolated servers. No client round trips between samples.
SELECT extract(epoch FROM clock_timestamp())
FROM generate_series(1, 15000) AS g(i)
CROSS JOIN LATERAL (SELECT pg_sleep(0.02 + g.i * 0)) AS tick;
