-- public.events access test. Run as postgres in the Supabase SQL editor.
-- One synthetic event is written and every change is rolled back: the block always ends with
-- an exception, so nothing is kept. Read the result in the error message:
--   "EVENTS RLS TEST: ALL PASS (n checks, rolled back)"  or  "EVENTS RLS TEST: FAIL ... (rolled back)".
do $test$
declare
  owner_id constant uuid := '8306d657-6f31-4b8b-a392-b4a3b40a0ad7';
  stranger constant uuid := '00000000-0000-4000-8000-00000000beef';
  probe constant text := '/zz-rls-probe';
  owner_email text;
  n bigint;
  fails text[] := '{}';
  checks int := 0;

begin
  select email into owner_email from auth.users where id = owner_id;
  if owner_email is null then fails := fails || 'owner uid not found in auth.users'; end if;

  -- 1. anonymous visitor can add the synthetic event, exactly as ui.js sends it
  checks := checks + 1;
  begin
    perform set_config('request.jwt.claims', '{"role":"anon"}', true);
    set local role anon;
    insert into public.events(type, path, device) values ('pageview', probe, 'desktop');
    reset role;
  exception when others then reset role; fails := fails || ('anon insert refused: ' || sqlerrm); end;

  -- 2. signed-in non-owner can add an event too (members are still visitors)
  checks := checks + 1;
  begin
    perform set_config('request.jwt.claims', json_build_object('role','authenticated','sub',stranger)::text, true);
    set local role authenticated;
    insert into public.events(type, path, device) values ('return-visit', probe, 'phone');
    reset role;
  exception when others then reset role; fails := fails || ('member insert refused: ' || sqlerrm); end;

  -- 3. tampering on insert: back-dated timestamp, forged member flag, free-text detail -> must be refused
  checks := checks + 1;
  begin
    perform set_config('request.jwt.claims', '{"role":"anon"}', true);
    set local role anon;
    insert into public.events(type, path, device, ts, member, detail) values ('pageview', probe, 'desktop', '2000-01-01', true, 'forged');
    reset role;
    fails := fails || 'anon could set ts/member/detail';
  exception when others then reset role; end;

  -- 4. tampering on insert: unknown event type / malformed path -> must be refused
  checks := checks + 1;
  begin
    perform set_config('request.jwt.claims', '{"role":"anon"}', true);
    set local role anon;
    insert into public.events(type, path, device) values ('admin-grant', '/x?<script>', 'desktop');
    reset role;
    fails := fails || 'anon could insert an unknown type / bad path';
  exception when others then reset role; end;

  -- the synthetic rows must exist (as postgres)
  checks := checks + 1;
  select count(*) into n from public.events where path = probe;
  if n <> 2 then fails := fails || format('expected 2 synthetic rows, found %s', n); end if;

  -- 5. owner reads them
  checks := checks + 1;
  perform set_config('request.jwt.claims', json_build_object('role','authenticated','sub',owner_id,'email',owner_email)::text, true);
  set local role authenticated;
  select count(*) into n from public.events where path = probe;
  reset role;
  if n <> 2 then fails := fails || format('owner sees %s of 2 rows', n); end if;

  -- 6. non-owner sees nothing
  checks := checks + 1;
  perform set_config('request.jwt.claims', json_build_object('role','authenticated','sub',stranger)::text, true);
  set local role authenticated;
  select count(*) into n from public.events where path = probe;
  reset role;
  if n <> 0 then fails := fails || format('non-owner sees %s rows', n); end if;

  -- 7. non-owner whose token carries the owner's email (e.g. unverified provider) still sees nothing
  checks := checks + 1;
  perform set_config('request.jwt.claims', json_build_object('role','authenticated','sub',stranger,'email',owner_email)::text, true);
  set local role authenticated;
  select count(*) into n from public.events where path = probe;
  reset role;
  if n <> 0 then fails := fails || format('non-owner with owner email sees %s rows', n); end if;

  -- 8. anonymous visitor sees nothing
  checks := checks + 1;
  begin
    perform set_config('request.jwt.claims', '{"role":"anon"}', true);
    set local role anon;
    select count(*) into n from public.events where path = probe;
    reset role;
    if n <> 0 then fails := fails || format('anon sees %s rows', n); end if;
  exception when insufficient_privilege then reset role; end;

  -- 9-14. nobody can change or remove events through the API roles (append-only), owner included
  declare
    who text; claims text; r text; verb text; stmt text;
  begin
    foreach who in array array['anon','stranger','owner'] loop
      claims := case who when 'anon' then '{"role":"anon"}'
        when 'stranger' then json_build_object('role','authenticated','sub',stranger)::text
        else json_build_object('role','authenticated','sub',owner_id,'email',owner_email)::text end;
      r := case who when 'anon' then 'anon' else 'authenticated' end;
      foreach verb in array array['update','delete'] loop
        checks := checks + 1;
        stmt := case verb when 'update' then format('update public.events set type = %L where path = %L', 'watch', probe)
                          else format('delete from public.events where path = %L', probe) end;
        begin
          perform set_config('request.jwt.claims', claims, true);
          execute format('set local role %I', r);
          execute stmt;
          get diagnostics n = row_count;
          reset role;
          if n <> 0 then fails := fails || format('%s could %s %s rows', who, verb, n); end if;
        exception when insufficient_privilege then reset role;
        end;
      end loop;
    end loop;
  end;

  -- 15. API roles cannot TRUNCATE (TRUNCATE ignores row-level security)
  foreach owner_email in array array['anon','authenticated'] loop
    checks := checks + 1;
    begin
      execute format('set local role %I', owner_email);
      truncate public.events;
      reset role;
      fails := fails || (owner_email || ' could TRUNCATE events');
    exception when insufficient_privilege then reset role; end;
  end loop;

  -- rows still intact after the tampering attempts
  checks := checks + 1;
  select count(*) into n from public.events where path = probe and type in ('pageview','return-visit');
  if n <> 2 then fails := fails || format('synthetic rows altered: %s left unchanged', n); end if;

  if cardinality(fails) = 0 then
    raise exception 'EVENTS RLS TEST: ALL PASS (% checks, rolled back)', checks;
  else
    raise exception 'EVENTS RLS TEST: FAIL % of % -> % (rolled back)', cardinality(fails), checks, array_to_string(fails, ' | ');
  end if;
end
$test$;
