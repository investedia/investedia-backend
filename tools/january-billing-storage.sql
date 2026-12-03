-- Unapplied architecture draft. No checkout, webhook, or member_plans writes.
begin;
create schema billing_private;
revoke all on schema billing_private from public, anon, authenticated;
grant usage on schema billing_private to service_role;

-- This binding is established by the authenticated server, never webhook metadata.
create table billing_private.customer_bindings (
  provider text not null,
  customer_id text not null,
  user_id uuid not null references auth.users(id) on delete cascade,
  primary key (provider, customer_id),
  unique (provider, user_id)
);

-- Successful insertion and entitlement projection belong to one transaction.
-- Retain a digest for duplicate-ID disagreement without keeping raw event data.
create table billing_private.processed_events (
  provider text not null,
  event_id text not null,
  received_digest text not null check (received_digest ~ '^[0-9a-f]{64}$'),
  occurred_at timestamptz not null,
  processed_at timestamptz not null default now(),
  primary key (provider, event_id)
);

create table billing_private.subscription_state (
  provider text not null,
  subscription_id text not null,
  customer_id text not null,
  price_id text not null,
  state text not null check (state in ('active','past_due','canceled','paused','trialing')),
  paid_through timestamptz,
  cancel_at timestamptz,
  refunded_at timestamptz,
  observed_at timestamptz not null,
  primary key (provider, subscription_id),
  foreign key (provider, customer_id)
    references billing_private.customer_bindings(provider, customer_id) on delete cascade
);

alter table billing_private.customer_bindings enable row level security;
alter table billing_private.processed_events enable row level security;
alter table billing_private.subscription_state enable row level security;
revoke all on all tables in schema billing_private from public, anon, authenticated;
grant select,insert,update,delete on all tables in schema billing_private to service_role;
commit;
