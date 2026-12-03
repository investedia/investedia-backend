-- Validate against a separate staging project before any production change.
begin;

alter table public.watchlists enable row level security;
revoke all on public.watchlists from public, anon, authenticated;
grant select, insert, update, delete on public.watchlists to authenticated;

create policy watchlist_authenticated_own_row
on public.watchlists for all to authenticated
using ((select auth.uid()) = user_id)
with check ((select auth.uid()) = user_id);

-- A permissive policy already in a project cannot bypass the ownership check.
create policy watchlist_owner_boundary
on public.watchlists as restrictive for all to authenticated
using ((select auth.uid()) = user_id)
with check ((select auth.uid()) = user_id);

create table public.saved_articles (
  user_id uuid not null references auth.users(id) on delete cascade,
  article_id text not null check (length(article_id) between 1 and 200),
  saved_at timestamptz not null default now(),
  primary key (user_id, article_id)
);

alter table public.saved_articles enable row level security;
revoke all on public.saved_articles from public, anon, authenticated;
grant select, insert, delete on public.saved_articles to authenticated;

create policy saved_article_authenticated_own_row
on public.saved_articles for all to authenticated
using ((select auth.uid()) = user_id)
with check ((select auth.uid()) = user_id);

create policy saved_article_owner_boundary
on public.saved_articles as restrictive for all to authenticated
using ((select auth.uid()) = user_id)
with check ((select auth.uid()) = user_id);

-- The browser can read its own plan. Only the server can assign plans.
revoke all on public.member_plans from public, anon, authenticated;
grant select on public.member_plans to authenticated;
create policy member_plan_owner_boundary
on public.member_plans as restrictive for select to authenticated
using ((select auth.uid()) = user_id);

-- The older helper takes a user ID and runs with elevated privileges.
revoke execute on function public.member_plan(uuid) from public, anon, authenticated;
grant execute on function public.member_plan(uuid) to service_role;

commit;
