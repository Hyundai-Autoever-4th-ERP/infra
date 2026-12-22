-- Only in an isolated sandbox with LT synthetic accounts.
DO $$ BEGIN
  IF (SELECT count(*) FROM items WHERE sku LIKE 'LT-%') <> 200
    OR EXISTS(SELECT FROM items WHERE sku LIKE 'BENCH-%') THEN
    RAISE EXCEPTION 'Expected a fresh ERP test fixture';
  END IF;
END $$;
INSERT INTO items(sku,name,category,unit,safety_stock,unit_price,active)
SELECT 'BENCH-'||lpad(i::text,6,'0'), '필터'||lpad(i::text,6,'0'),
       CASE WHEN i%2=0 THEN '전기' ELSE '소모품' END,'EA',0,1200,i%5<>0
FROM generate_series(1,100000) i;
ANALYZE items;
