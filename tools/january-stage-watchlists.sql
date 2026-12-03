-- Bootstrap only for a newly created, synthetic-only staging project.
-- Leave hosted production schema and default grants untouched.
begin;
create table public.watchlists (
  user_id uuid primary key references auth.users(id) on delete cascade,
  items jsonb not null default '{"a":[],"c":[]}',
  updated_at timestamptz not null default now()
);
alter table public.watchlists enable row level security;
commit;
