"""The watcher requires every configured context, including delayed reports."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / 'plugins/ship/skills/ship/scripts/watch-checks.sh'


class WatchChecksTests(unittest.TestCase):
    def watch(self, classic='build', rules='', rows='pass\tbuild\thttps://example.com/run', ignore='',
              view='example/repo\tmain', events='', runs='', skipped='', timeout='0', events_fail_once='', state='',
              all_rows=None, later_rows=None, active='', checks_fail='', start='0'):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            gh = directory / 'gh'
            gh.write_text('''#!/bin/sh
case "$1 $2" in
  'pr view') case "$*" in *mergeable*) printf '%s\\n' "$STATE" ;; *) printf '%s\\n' "$VIEW" ;; esac ;;
  'pr checks') case "$*" in
      *--required*) printf '%s\\n' "$ROWS" ;;
      *) echo checks >> "$CALLS.order"
         [ -z "$CHECKS_FAIL" ] || { echo 'gh: Server Error (HTTP 502)' >&2; exit 1; }
         # LATER_ROWS: the rows of every poll after the first.
         rows="$ALL_ROWS"; [ -z "$LATER_ROWS" ] || [ ! -e "$CALLS.polled" ] || rows="$LATER_ROWS"; : > "$CALLS.polled"
         [ -n "$rows" ] || { echo "no checks reported on the 'feature' branch" >&2; exit 1; }
         printf '%s\\n' "$rows" ;;
    esac ;;
  'api repos/example/repo/actions/runs?head_sha='*) echo runs >> "$CALLS.order"
    [ "$ACTIVE" != FAIL ] || exit 1; for arg; do jq_filter="$arg"; done; printf '%s' "$ACTIVE" | jq -r "$jq_filter" ;;
  'api repos/example/repo/branches/main/protection/required_status_checks')
    [ "$CLASSIC" != ERROR ] || { echo 'gh: Server Error (HTTP 502)' >&2; exit 1; }
    [ "$CLASSIC" != NOTPROTECTED ] || { echo 'gh: Branch not protected (HTTP 404)' >&2; exit 1; }
    printf '%s\\n' "$CLASSIC" ;;
  'api repos/example/repo/rules/branches/main')
    [ "$RULES" != ERROR ] || { echo 'gh: Server Error (HTTP 502)' >&2; exit 1; }
    [ "$RULES" != NOTPROTECTED ] || { echo 'gh: Branch not protected (HTTP 404)' >&2; exit 1; }
    printf '%s\\n' "$RULES" ;;
  'api repos/example/repo/issues/7349/events') [ "$EVENTS" != ERROR ] || exit 1
    # EVENTS_FAIL_ONCE: the first events read fails, later reads succeed.
    [ -z "$EVENTS_FAIL_ONCE" ] || [ -e "$CALLS.events" ] || { : > "$CALLS.events"; exit 1; }
    printf '%s\\n' "$EVENTS" ;;
  'api repos/example/repo/actions/runs/'*'/jobs?filter=latest')
    id="${2%/jobs*}"
    printf '%s\\n' "$SKIPPED" | awk -v id="${id##*/}" '$1 == id {print $2}' ;;
  'api repos/example/repo/actions/runs/'*)
    printf 'run %s\\n' "${2##*/}" >> "$CALLS"
    # RUNS rows: id head_sha created_at run_started_at; print the field the jq filter asks for.
    case "$*" in *run_started_at*) field=4 ;; *) field=3 ;; esac
    printf '%s\\n' "$RUNS" | awk -v id="${2##*/}" -v f="$field" '$1 == id {print $2 "\\t" $f; found = 1} END {exit !found}' ;;
  *) echo "unexpected gh call: $*" >&2; exit 99 ;;
esac
''')
            gh.chmod(0o755)
            sleep = directory / 'sleep'
            sleep.write_text('#!/bin/sh\n')
            sleep.chmod(0o755)
            env = {**os.environ, 'PATH': f'{directory}{os.pathsep}{os.environ["PATH"]}',
                   'CLASSIC': classic, 'RULES': rules, 'ROWS': rows, 'WATCH_CHECKS_IGNORE': ignore,
                   'ALL_ROWS': rows if all_rows is None else all_rows, 'LATER_ROWS': later_rows or '',
                   'ACTIVE': active or '{"workflow_runs": []}', 'CHECKS_FAIL': checks_fail,
                   'VIEW': view, 'EVENTS': events, 'RUNS': runs, 'SKIPPED': skipped,
                   'EVENTS_FAIL_ONCE': events_fail_once,
                   'STATE': state,
                   'CALLS': str(directory / 'calls')}
            result = subprocess.run(['bash', str(WATCH), '7349', start, timeout],
                                    env=env, capture_output=True, text=True, timeout=10)
            calls = directory / 'calls'
            result.run_reads = calls.read_text().splitlines() if calls.exists() else []
            order = directory / 'calls.order'
            result.order = order.read_text().split() if order.exists() else []
            return result

    def test_missing_required_aggregate_stays_pending(self):
        result = self.watch(classic='build\nci-gate · required aggregate')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('ci-gate · required aggregate', result.stdout)

    def test_rules_context_joins_classic_contexts(self):
        result = self.watch(rules='rules-only')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_all_required_contexts_pass(self):
        result = self.watch(rules='rules-only', rows='pass\tbuild\turl\npass\trules-only\turl')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unknown_required_set_fails_closed(self):
        for classic, rules in (('ERROR', 'ERROR'), ('ERROR', ''), ('ERROR', 'build'), ('build', 'ERROR')):
            with self.subTest(classic=classic, rules=rules):
                result = self.watch(classic=classic, rules=rules)
                self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
                self.assertIn('required contexts', result.stdout)

    def test_a_base_that_requires_no_check_requires_every_reported_check(self):
        for classic in ('', 'NOTPROTECTED'):
            for all_rows, ignore, code, extra in (
                    ('pass\tbuild\turl\nskipping\tlint\turl', '', 0, {}),
                    ('pass\tbuild\turl\nfail\tlint\turl', '', 1, {}),
                    ('pass\tbuild\turl\npending\tlint\turl', '', 3, {}),
                    ('pass\tbuild\turl\npending\tMerge Queue Gate\turl', 'Merge Queue Gate', 0, {}),
                    ('', '', 4, {}),
                    ('pending\tMerge Queue Gate\turl', 'Merge Queue Gate', 4, {}),
                    # An unfinished workflow run, a failed checks read, or a failed runs read stays pending.
                    ('pass\tbuild\turl', '', 3, {'active': '{"workflow_runs": [{"id": 5, "name": "CI", "status": "in_progress", "conclusion": null}, {"id": 4, "name": "Lint", "status": "completed", "conclusion": "success"}]}'}),
                    # A run whose reported checks are all ignored, such as a queue gate, holds nothing.
                    ('pass\tbuild\turl\npending\tMerge Queue Gate\thttps://github.com/example/repo/actions/runs/9/job/1',
                     'Merge Queue Gate', 0, {'active': '{"workflow_runs": [{"id": 9, "name": "Queue", "status": "queued", "conclusion": null}]}'}),
                    ('pass\tbuild\thttps://github.com/example/repo/actions/runs/9/job/2\n'
                     'pending\tMerge Queue Gate\thttps://github.com/example/repo/actions/runs/9/job/1',
                     'Merge Queue Gate', 3, {'active': '{"workflow_runs": [{"id": 9, "name": "Queue", "status": "queued", "conclusion": null}]}', 'view': 'example/repo\tmain\tHEAD\ttrue\t7349'}),
                    ('', '', 3, {'checks_fail': '1'}),
                    ('pass\tbuild\turl', '', 3, {'active': 'FAIL'}),
                    # A cancelled run, such as a concurrency cancel, adds no row.
                    ('pass\tbuild\turl', '', 0, {'active': '{"workflow_runs": [{"id": 6, "name": "CI", "status": "completed", "conclusion": "cancelled"}]}'}),
                    # A run that failed at startup reports no check, so the runs read fails the wait.
                    ('pass\tbuild\turl', '', 1, {'active': '{"workflow_runs": [{"id": 7, "name": "Deploy", "status": "completed", "conclusion": "startup_failure", "html_url": "https://github.com/example/repo/actions/runs/7"}, {"id": 6, "name": "CI", "status": "completed", "conclusion": "cancelled"}]}'}),
                    # Checks that first report on a later poll are required, and the start bound waits for them.
                    ('', '', 0, {'later_rows': 'pass\tbuild\turl', 'start': '600', 'timeout': '600'}),
                    ('pass\tbuild\turl', '', 1, {'later_rows': 'pass\tbuild\turl\nfail\tlint\turl',
                                                   'start': '600', 'timeout': '600', 'active': '{"workflow_runs": [{"id": 5, "name": "CI", "status": "in_progress", "conclusion": null}, {"id": 4, "name": "Lint", "status": "completed", "conclusion": "success"}]}'})):
                with self.subTest(classic=classic, all_rows=all_rows, ignore=ignore, extra=extra):
                    # The required-only read of an unprotected base reports nothing.
                    result = self.watch(classic=classic, rows='', all_rows=all_rows, ignore=ignore, **extra)
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    # A run complete at the runs read has all its check runs for the checks read after it.
                    self.assertEqual(result.order[:2], ['runs', 'checks'])
                    if 'startup_failure' in extra.get('active', ''):
                        self.assertIn('fail\tDeploy run\thttps://github.com/example/repo/actions/runs/7', result.stdout)
                    if code == 4:
                        self.assertIn('WATCH_CHECKS_IGNORE removed every required context' if ignore
                                      else 'the base requires no check and the head reports none', result.stdout)
        # A draft-era run that skipped a job holds its checks on a ready PR, as on a protected base.
        result = self.watch(classic='', rows='', view='example/repo\tmain\tHEAD\tfalse\t7349',
                            all_rows='pass\tci-gate\thttps://github.com/example/repo/actions/runs/111/job/5',
                            events='2026-11-30T10:00:00Z', runs='111 HEAD 2026-11-30T09:00:00Z 2026-11-30T09:00:00Z',
                            skipped='111 integration')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('run 111 started while the PR was a draft and skipped a job', result.stdout)

    def test_either_api_can_supply_contexts(self):
        for classic, rules in (('build', ''), ('', 'build'), ('NOTPROTECTED', 'build')):
            with self.subTest(classic=classic, rules=rules):
                result = self.watch(classic=classic, rules=rules)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ignore_uses_exact_newline_separated_names(self):
        required = 'build\nMerge Queue Gate\nother queue'
        result = self.watch(classic=required, ignore='Merge Queue Gate\nother queue')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.watch(classic=required, ignore='Merge Queue')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_ignore_that_empties_the_required_set_fails_closed(self):
        result = self.watch(classic='Merge Queue Gate', ignore='Merge Queue Gate')
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn('WATCH_CHECKS_IGNORE removed every required context', result.stdout)

    def test_conflicted_pr_stops_the_wait(self):
        for state, conflicted in (('CONFLICTING DIRTY', True), ('MERGEABLE DIRTY', True),
                                  ('CONFLICTING UNKNOWN', True), ('UNKNOWN UNKNOWN', False)):
            with self.subTest(state=state):
                result = self.watch(rows='', state=state)
                self.assertEqual(result.returncode == 5, conflicted, result.stdout + result.stderr)
                self.assertEqual('branch conflicts with main; CI will not start' in result.stdout, conflicted)

    def test_skipped_required_context_counts_as_done(self):
        result = self.watch(rows='skipping\tbuild\turl')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_nonpassing_required_context_refuses_success(self):
        for bucket, expected in (('fail', 1), ('cancel', 1), ('pending', 3)):
            with self.subTest(bucket=bucket):
                result = self.watch(rows=f'{bucket}\tbuild\turl')
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_ready_pr_counts_a_draft_run_only_when_it_skipped_no_job(self):
        rows = 'pass\tci-gate\thttps://github.com/example/repo/actions/runs/111/job/5'
        ready = 'example/repo\tmain\tHEAD\tfalse\t7349'
        event = '2026-11-30T10:00:00Z'
        draft_run = '111 HEAD 2026-11-30T09:00:00Z 2026-11-30T09:00:00Z'
        for name, view, events, runs, skipped, expected in (
                ('draft run skipped integration', ready, event, draft_run, '111 integration', 3),
                ('draft run skipped no job', ready, event, draft_run, '', 0),
                ('re-run of a draft run', ready, event, '111 HEAD 2026-11-30T09:00:00Z 2026-11-30T11:00:00Z',
                 '111 integration', 3),
                ('events lookup fails', ready, 'ERROR', '111 HEAD 2026-11-30T11:00:00Z 2026-11-30T11:00:00Z', '', 3),
                ('never a draft', ready, '', draft_run, '111 integration', 0),
                ('other head', ready, event, '111 OLD 2026-11-30T11:00:00Z 2026-11-30T11:00:00Z', '', 3),
                ('run lookup fails', ready, event, '', '', 3),
                ('run created after ready', ready, event, '111 HEAD 2026-11-30T10:00:00Z 2026-11-30T10:00:00Z',
                 '111 integration', 0),
                ('draft PR', 'example/repo\tmain\tHEAD\ttrue\t7349', event, draft_run, '111 integration', 0)):
            with self.subTest(name=name):
                result = self.watch(classic='ci-gate', rows=rows, view=view, events=events, runs=runs,
                                    skipped=skipped)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected == 3:
                    self.assertIn('pending\tci-gate', result.stdout)
                self.assertEqual('run 111 started while the PR was a draft and skipped a job' in result.stdout,
                                 name in ('draft run skipped integration', 're-run of a draft run'))

    def test_failed_events_lookup_is_retried_on_the_next_poll(self):
        rows = 'pass\tci-gate\thttps://github.com/example/repo/actions/runs/111/job/5'
        result = self.watch(classic='ci-gate', rows=rows, view='example/repo\tmain\tHEAD\tfalse\t7349',
                            events='2026-11-30T10:00:00Z', timeout='600', events_fail_once='1',
                            runs='111 HEAD 2026-11-30T11:00:00Z 2026-11-30T11:00:00Z')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rows_from_one_run_read_that_run_once_per_poll(self):
        link = 'https://github.com/example/repo/actions/runs/111/job/'
        result = self.watch(classic='build\nci-gate', rows=f'pass\tbuild\t{link}5\npass\tci-gate\t{link}6',
                            view='example/repo\tmain\tHEAD\tfalse\t7349', events='2026-11-30T10:00:00Z',
                            runs='111 HEAD 2026-11-30T09:00:00Z 2026-11-30T09:00:00Z')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.run_reads, ['run 111'])


if __name__ == '__main__':
    unittest.main()
