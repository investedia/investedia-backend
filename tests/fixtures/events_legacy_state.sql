-- public.events as it was before 20261208_events_owner_only.sql (email replaced by a placeholder).
create table public.events(id bigint generated always as identity primary key, ts timestamptz not null default now(), type text not null,
  path text, ref text, entry boolean, device text, tz text, lang text, member boolean, detail text);
alter table public.events enable row level security;
grant select, update, delete, truncate, references, trigger on public.events to anon, authenticated;
grant insert (type, path, ref, entry, device, tz, lang, member, detail) on public.events to anon, authenticated;
alter table public.events add constraint events_type_check check (type = any (array['pageview','signup','login','watch']));
alter table public.events add constraint events_device_check check (device = any (array['phone','tablet','desktop']));
alter table public.events add constraint events_detail_check check (char_length(detail) <= 120);
create policy events_owner_read on public.events for select to authenticated using ((select auth.uid()) = '8306d657-6f31-4b8b-a392-b4a3b40a0ad7'::uuid);
create policy events_owner_read_guard on public.events as restrictive for select to public using ((select auth.uid()) = '8306d657-6f31-4b8b-a392-b4a3b40a0ad7'::uuid);
create policy "owner reads events" on public.events for select to authenticated using ((auth.jwt()->>'email') = any(array['owner@example.test']));
create policy "visitors add events" on public.events for insert to anon, authenticated with check (true);
