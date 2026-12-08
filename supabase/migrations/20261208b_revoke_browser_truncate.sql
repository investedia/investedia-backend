-- Browser roles (anon, authenticated) held TRUNCATE, REFERENCES and TRIGGER on every public table
-- (2026-12-08 audit). TRUNCATE bypasses row-level security, and the site never uses any of the three.
-- Row access stays governed by each table's RLS policies. Safe to re-run.
do $$
declare t record;
begin
  for t in select tablename from pg_tables where schemaname = 'public' loop
    execute format('revoke truncate, references, trigger on public.%I from anon, authenticated', t.tablename);
  end loop;
end $$;

-- Tables created later do not get these privileges either.
alter default privileges in schema public revoke truncate, references, trigger on tables from anon, authenticated;
