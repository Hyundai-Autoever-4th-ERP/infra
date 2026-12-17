-- auth_db에서 소유자 auth_app으로 한 번 실행한다.
BEGIN;
CREATE OR REPLACE VIEW public.notification_recipients WITH (security_barrier = true) AS
    SELECT employee_number, role FROM public.users
    WHERE status = 'ACTIVE' AND tenancy_type = 'HQ'
      AND ((current_user = 'sales_app' AND role = 'HQ_MANAGER')
        OR (current_user IN ('inventory_app', 'procurement_app') AND role = 'HQ_STAFF'));
GRANT CONNECT ON DATABASE auth_db TO sales_app, inventory_app, procurement_app;
GRANT USAGE ON SCHEMA public TO sales_app, inventory_app, procurement_app;
GRANT SELECT ON public.notification_recipients TO sales_app, inventory_app, procurement_app;
COMMIT;
