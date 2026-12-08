-- SECURITY DEFINER functions were executable by anon and authenticated (2026-12-08 audit).
--   * ingest_alert_articles(text, jsonb, boolean): the v1 alert ingest (alert_follows/alert_events,
--     Resend). Token-protected, but open to unlimited guessing over /rest/v1/rpc. Neither the site
--     nor the Workers call it (alerts v2 use the Worker and Brevo). Only service_role keeps it.
--   * send_welcome_email(): a trigger function on auth.users. Triggers do not need EXECUTE at fire
--     time, and it cannot be called through the API, so revoking is housekeeping only.
-- member_plan(uuid) is handled in 20261203_account_isolation.sql (backend #152).
-- Safe to re-run; skips functions that do not exist.
do $$
declare f regprocedure;
begin
  for f in select p.oid::regprocedure from pg_proc p
           where p.pronamespace = 'public'::regnamespace
             and p.proname in ('ingest_alert_articles', 'send_welcome_email') loop
    execute format('revoke execute on function %s from public, anon, authenticated', f);
    execute format('grant execute on function %s to service_role', f);
  end loop;
end $$;
