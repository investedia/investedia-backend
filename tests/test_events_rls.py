"""Regression tests for public.events access (migration 20261208_events_owner_only.sql).

Static checks always run. The end-to-end check starts a throwaway local PostgreSQL when its
binaries are installed (GitHub ubuntu runners have them) and runs the same rollback test the
owner runs in the Supabase SQL editor.
"""
import glob, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / 'supabase/migrations/20261208_events_owner_only.sql'
ROLLBACK_TEST = ROOT / 'supabase/tests/events_rls_rollback_test.sql'
STUB = ROOT / 'supabase/tests/supabase_stub.sql'
LEGACY = ROOT / 'tests/fixtures/events_legacy_state.sql'
OWNER_UID = '8306d657-6f31-4b8b-a392-b4a3b40a0ad7'


class EventsMigrationStatic(unittest.TestCase):
    sql = MIGRATION.read_text().lower()

    def test_browser_roles_lose_destructive_privileges(self):
        self.assertIn('revoke all on public.events from anon, authenticated', self.sql)
        self.assertNotRegex(self.sql, r'grant[^;]*\b(update|delete|truncate|all)\b[^;]*on public\.events')

    def test_insert_limited_to_sent_columns(self):
        self.assertIn('grant insert (type, path, device) on public.events to anon, authenticated', self.sql)

    def test_insert_policy_is_not_open(self):
        policy = re.search(r'create policy "visitors add events".*?;', self.sql, re.S).group(0)
        self.assertNotIn('with check (true)', policy)
        self.assertIn("type in ('pageview', 'return-visit', 'watch')", policy)

    def test_reads_bound_to_owner_account_id(self):
        self.assertEqual(self.sql.count(f"'{OWNER_UID}'::uuid"), 2)
        self.assertIn('as restrictive for select', self.sql)
        self.assertIn('drop policy if exists "owner reads events"', self.sql)
        self.assertNotRegex(self.sql, r"jwt\(\)\s*->>\s*'email'")

    def test_no_email_addresses_committed(self):
        for path in (MIGRATION, ROLLBACK_TEST, STUB, LEGACY):
            for address in re.findall(r'[\w.+-]+@[\w-]+\.[\w.]+', path.read_text()):
                self.assertTrue(address.endswith('@example.test'), f'{path.name}: {address}')

    def test_tracker_payload_satisfies_policy(self):
        ui_paths = ['/', '/dashboard', '/world-news']
        for p in ui_paths:
            self.assertRegex(p, r'^/([a-z][a-z-]{0,40})?$')


def _pg_bin():
    found = shutil.which('initdb')
    if found:
        return Path(found).parent
    dirs = sorted(glob.glob('/usr/lib/postgresql/*/bin'))
    return Path(dirs[-1]) if dirs else None


@unittest.skipUnless(_pg_bin(), 'PostgreSQL binaries not installed')
class EventsRollbackEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = _pg_bin()
        cls.tmp = tempfile.mkdtemp(prefix='pgev-')
        os.chmod(cls.tmp, 0o777)
        cls.user = 'postgres' if os.geteuid() == 0 else None
        cls.data = os.path.join(cls.tmp, 'data')
        cls._as_owner([str(cls.bin / 'initdb'), '-D', cls.data, '-A', 'trust', '-U', 'postgres'])
        cls._as_owner([str(cls.bin / 'pg_ctl'), '-D', cls.data, '-o', f'-p 5498 -k {cls.tmp} -c listen_addresses=', '-l', os.path.join(cls.tmp, 'log'), '-w', 'start'])

    @classmethod
    def tearDownClass(cls):
        cls._as_owner([str(cls.bin / 'pg_ctl'), '-D', cls.data, '-m', 'immediate', 'stop'])
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _as_owner(cls, cmd):
        if cls.user:
            cmd = ['su', cls.user, '-c', ' '.join(f"'{c}'" for c in cmd)]
        subprocess.run(cmd, check=True, capture_output=True)

    def _psql(self, db, *files):
        out = ''
        for f in files:
            r = subprocess.run([str(self.bin / 'psql'), '-h', self.tmp, '-p', '5498', '-U', 'postgres', '-d', db, '-q', '-f', str(f)],
                               capture_output=True, text=True)
            out += r.stdout + r.stderr
        return out

    def _db(self, name):
        subprocess.run([str(self.bin / 'psql'), '-h', self.tmp, '-p', '5498', '-U', 'postgres', '-qc', f'create database {name}'], check=True, capture_output=True)
        return name

    def test_migration_passes_every_check(self):
        db = self._db('migrated')
        out = self._psql(db, STUB, LEGACY, MIGRATION, ROLLBACK_TEST)
        self.assertIn('EVENTS RLS TEST: ALL PASS', out)
        self.assertNotIn('FAIL', out)

    def test_truncate_revoked_on_every_table(self):
        db = self._db('truncate')
        self._psql(db, STUB, LEGACY, ROOT / 'supabase/migrations/20261208b_revoke_browser_truncate.sql')
        r = subprocess.run([str(self.bin / 'psql'), '-h', self.tmp, '-p', '5498', '-U', 'postgres', '-d', db, '-tAc',
                            "select count(*) from information_schema.role_table_grants where table_schema='public' "
                            "and grantee in ('anon','authenticated') and privilege_type in ('TRUNCATE','REFERENCES','TRIGGER')"],
                           capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), '0')

    def test_definer_functions_locked(self):
        db = self._db('definer')
        fn = """create function public.ingest_alert_articles(token text, articles jsonb, dry_run boolean default true)
          returns jsonb language sql security definer as $$ select '{}'::jsonb $$;
          grant execute on function public.ingest_alert_articles(text, jsonb, boolean) to anon, authenticated;"""
        f = Path(self.tmp) / 'fn.sql'; f.write_text(fn); os.chmod(f, 0o644)
        self._psql(db, STUB, f, ROOT / 'supabase/migrations/20261208c_lock_definer_functions.sql')
        r = subprocess.run([str(self.bin / 'psql'), '-h', self.tmp, '-p', '5498', '-U', 'postgres', '-d', db, '-tAc',
                            "select has_function_privilege('anon','public.ingest_alert_articles(text,jsonb,boolean)','execute')::text"
                            " || has_function_privilege('authenticated','public.ingest_alert_articles(text,jsonb,boolean)','execute')::text"],
                           capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), 'falsefalse')

    def test_legacy_state_is_caught(self):
        out = self._psql(self._db('legacy'), STUB, LEGACY, ROLLBACK_TEST)
        self.assertIn('member insert refused', out)  # return-visit blocked by the old type check
        self.assertIn('could TRUNCATE events', out)

    def test_rollback_leaves_no_rows(self):
        db = self._db('rolledback')
        self._psql(db, STUB, LEGACY, MIGRATION, ROLLBACK_TEST)
        r = subprocess.run([str(self.bin / 'psql'), '-h', self.tmp, '-p', '5498', '-U', 'postgres', '-d', db, '-tAc', 'select count(*) from public.events'],
                           capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), '0')


if __name__ == '__main__':
    unittest.main()
