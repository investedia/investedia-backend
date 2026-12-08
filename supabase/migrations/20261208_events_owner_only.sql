-- public.events: first-party usage events (pageview, return-visit, watch) sent by assets/js/ui.js
-- after analytics consent. Records the owner-only read policies applied in the dashboard on
-- 2026-12-08 and closes the remaining gaps found by supabase/tests/events_rls_rollback_test.sql:
--   * the browser roles could insert into every column except id/ts (member, detail, ref, ...);
--   * the browser roles held UPDATE/DELETE/TRUNCATE (TRUNCATE ignores row-level security);
--   * the insert policy accepted any value (no check), including back-dated timestamps;
--   * an older read policy matched the owner by token email instead of account id;
--   * the type check did not allow 'return-visit', which ui.js sends for returning visitors.
-- Safe to re-run.

create table if not exists public.events (
  id bigint generated always as identity primary key,
  ts timestamptz not null default now(),
  type text not null,
  path text, ref text, entry boolean, device text, tz text, lang text, member boolean, detail text
);
alter table public.events enable row level security;

alter table public.events drop constraint if exists events_type_check;
alter table public.events add constraint events_type_check
  check (type = any (array['pageview', 'return-visit', 'watch', 'signup', 'login']));

-- Privileges: browsers may only add the three columns ui.js sends; the owner reads through RLS.
revoke all on public.events from anon, authenticated;
grant insert (type, path, device) on public.events to anon, authenticated;
grant select on public.events to authenticated;

-- Read: the owner account only. The restrictive guard keeps any future permissive policy from widening it.
drop policy if exists "owner reads events" on public.events;
drop policy if exists events_owner_read on public.events;
drop policy if exists events_owner_read_guard on public.events;
create policy events_owner_read on public.events for select to authenticated
  using ((select auth.uid()) = '8306d657-6f31-4b8b-a392-b4a3b40a0ad7'::uuid);
create policy events_owner_read_guard on public.events as restrictive for select to public
  using ((select auth.uid()) = '8306d657-6f31-4b8b-a392-b4a3b40a0ad7'::uuid);

-- Write: only the measured event types, a simple page path and a device class (matches ui.js).
drop policy if exists "visitors add events" on public.events;
create policy "visitors add events" on public.events for insert to anon, authenticated
  with check (
    type in ('pageview', 'return-visit', 'watch')
    and (path is null or path ~ '^/([a-z][a-z-]{0,40})?$')
    and (device is null or device in ('phone', 'tablet', 'desktop'))
  );
-- No UPDATE or DELETE policy and no such privilege: events are append-only for browser roles.
