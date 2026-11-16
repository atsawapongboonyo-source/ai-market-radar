"""Offline fixtures only; no provider, task, credential or live-service access."""
import copy
from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from rotation_stock_automation import run_cycle, preflight, cycle_lock, CycleError
import test_rotation_stock as fixtures
NOW = fixtures.NOW
universe = fixtures.universe


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.feature = self.root / 'stock-decision-v1'
        (self.feature / 'runtime/data').mkdir(parents=True)
        self.u = universe()
        self.payload = fixtures.StockContractTests().payload()
        (self.feature / 'runtime/data/rotation-stock-universe-v1.json').write_text(json.dumps(self.u))
        (self.feature / 'stock-automation.json').write_text(json.dumps({'enabled': True, 'universe_version': self.u['version']}))
        self.live = {'status': 'RESEARCH_ONLY', **self.payload}
        self.runner = Mock()
        self.reader = Mock(return_value=self.live)
        self.env = patch.dict(os.environ, {'ALPACA_DATA_KEY_ID': '', 'ALPACA_DATA_SECRET_KEY': ''})
        self.env.start(); self.addCleanup(self.env.stop)

    def write_summary(self):
        (self.feature / 'public-summary.json').write_text(json.dumps(self.payload))

    def run_cycle(self):
        return run_cycle(self.root, self.feature, NOW, runner=self.runner, live_reader=self.reader)

    def test_collect_once_and_verify_before_health_success(self):
        def worker(root, feature, mode):
            self.assertEqual(mode, 'collect')
            self.write_summary()
            return {'status': 'COLLECTED', 'session': '2026-10-20'}
        self.runner.side_effect = worker
        first = self.run_cycle()
        self.assertEqual(first['status'], 'UP_TO_DATE')
        self.assertFalse(first['published'])
        self.assertEqual(self.run_cycle()['status'], 'UP_TO_DATE')
        self.runner.assert_called_once()
        health = json.loads((self.feature / 'stock-health.json').read_text())
        self.assertEqual(health['stock_rows'], 1)

    def test_publish_after_collect_in_separate_modes_and_verify(self):
        def worker(root, feature, mode):
            if mode == 'collect':
                self.write_summary()
                return {'status': 'COLLECTED', 'session': '2026-10-20'}
            return {'http': 200, 'response': {'status': 'ACCEPTED'}}
        self.runner.side_effect = worker
        self.reader.side_effect = [{'status': 'BLOCKED'}, self.live]
        self.assertTrue(self.run_cycle()['published'])
        self.assertEqual([c.args[2] for c in self.runner.call_args_list], ['collect', 'publish'])

    def test_stale_universe_no_network_or_child_calls(self):
        self.u['funds']['XLE']['known_at'] = (NOW - timedelta(days=8)).isoformat()
        (self.feature / 'runtime/data/rotation-stock-universe-v1.json').write_text(json.dumps(self.u))
        self.assertEqual(self.run_cycle()['error_code'], 'STALE_UNIVERSE')
        self.runner.assert_not_called(); self.reader.assert_not_called()

    def test_manual_collector_also_rejects_expired_membership_before_fetch(self):
        from rotation_stock_collector import collect
        fetcher = Mock(side_effect=AssertionError('Provider must not be called'))
        with self.assertRaises(CycleError):
            collect(self.feature, self.u, NOW + timedelta(days=8), fetcher=fetcher)
        fetcher.assert_not_called()

    def test_future_asof_and_future_known_at_fail_preflight(self):
        for field, value in [('known_at', (NOW + timedelta(seconds=1)).isoformat()), ('as_of', '2026-10-21')]:
            u = copy.deepcopy(self.u); u['funds']['XLE'][field] = value
            with self.assertRaises(CycleError): preflight(u, NOW)

    def test_disabled_or_version_mismatch_no_calls(self):
        for config, error in [({'enabled': False}, 'AUTOMATION_DISABLED'),
                              ({'enabled': True, 'universe_version': 'other'}, 'INVALID_UNIVERSE')]:
            (self.feature / 'stock-automation.json').write_text(json.dumps(config))
            self.assertEqual(self.run_cycle()['error_code'], error)
        self.runner.assert_not_called(); self.reader.assert_not_called()

    def test_failed_collect_does_not_publish_or_destroy_previous_summary(self):
        # Invalid old summary is retained as evidence, never relabelled fresh.
        old = self.feature / 'public-summary.json'; old.write_text('{"old":true}')
        self.runner.return_value = {'status': 'BLOCKED'}
        self.assertEqual(self.run_cycle()['error_code'], 'COLLECT_FAILED')
        self.assertEqual(old.read_text(), '{"old":true}')
        self.assertEqual(self.runner.call_count, 1); self.reader.assert_not_called()

    def test_publish_failure_retries_existing_data_without_market_download(self):
        self.write_summary()
        self.reader.return_value = {'status': 'BLOCKED'}
        self.runner.return_value = {'http': 409, 'response': {'error_code': 'BASELINE_REQUIRED'}}
        for _ in range(2):
            self.assertEqual(self.run_cycle()['error_code'], 'PUBLISH_FAILED')
        self.assertEqual([c.args[2] for c in self.runner.call_args_list], ['publish', 'publish'])
        self.assertEqual(json.loads((self.feature / 'public-summary.json').read_text()), self.payload)

    def test_http_200_is_not_success_without_live_matching_rows(self):
        self.write_summary(); self.reader.return_value = {'status': 'BLOCKED'}
        self.runner.return_value = {'http': 200, 'response': {'status': 'UNCHANGED'}}
        self.assertEqual(self.run_cycle()['error_code'], 'LIVE_VERIFICATION_FAILED')

    def test_raw_exception_and_credential_never_in_health(self):
        self.write_summary(); self.reader.return_value = {'status': 'BLOCKED'}
        self.runner.side_effect = RuntimeError('private-value')
        self.assertEqual(self.run_cycle()['error_code'], 'CYCLE_UNAVAILABLE')
        self.assertNotIn('private-value', (self.feature / 'stock-health.json').read_text())
        with patch.dict(os.environ, {'ALPACA_DATA_KEY_ID': 'private-value'}):
            self.assertEqual(self.run_cycle()['error_code'], 'CREDENTIAL_CONTEXT_PRESENT')
        self.assertNotIn('private-value', (self.feature / 'stock-health.json').read_text())

    def test_concurrent_lock_skips_and_preserves_active_writer_health(self):
        health = self.feature / 'stock-health.json'; health.write_text('{"active":true}')
        with cycle_lock(self.feature / 'stock-cycle.lock'):
            self.assertEqual(self.run_cycle()['status'], 'SKIPPED')
        self.assertEqual(health.read_text(), '{"active":true}')
        self.runner.assert_not_called()
        # Reopening the leftover file works after the handle is released.
        self.write_summary()
        self.assertEqual(self.run_cycle()['status'], 'UP_TO_DATE')

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell child integration')
    def test_windows_real_children_use_distinct_collect_publish_modes(self):
        from rotation_stock_automation import child_runner
        # SIMULATED launcher in a disposable directory: no DPAPI or network.
        payload = json.dumps(self.payload)
        script = '''param($CollectorRoot,$FeatureRoot,$Mode)
Add-Content -LiteralPath (Join-Path $FeatureRoot 'fixture-modes.txt') -Value $Mode
if ($Mode -eq 'collect') {
$body=@'
''' + payload + '''
'@
[IO.File]::WriteAllText((Join-Path $FeatureRoot 'public-summary.json'),$body)
Write-Output '{"status":"COLLECTED","session":"2026-10-20"}'
} else { Write-Output '{"http":200,"response":{"status":"ACCEPTED"}}' }
'''
        (self.feature / 'rotation-stock-local.ps1').write_text(script)
        self.reader.side_effect = [{'status': 'BLOCKED'}, self.live]
        result = run_cycle(self.root, self.feature, NOW, runner=child_runner, live_reader=self.reader)
        self.assertEqual(result['status'], 'UP_TO_DATE')
        self.assertEqual((self.feature / 'fixture-modes.txt').read_text().split(), ['collect', 'publish'])


if __name__ == '__main__':
    unittest.main()
