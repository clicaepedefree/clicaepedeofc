"""See route_roundtrip_native for CI command and required local images."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import route_roundtrip_native as fixture


EXPECTED = [('old', 'blocked'), ('old', 'managed'), ('managed', 'managed'),
            ('managed', 'managed'), ('blocked', 'blocked'), ('old', 'blocked')]


class FixtureTest(unittest.TestCase):
    def test_fail_closed_before_docker(self):
        env = {fixture.OPT_IN: 'true', 'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Linux',
               'RUNNER_ENVIRONMENT': 'github-hosted', 'ImageOS': 'ubuntu24'}
        with patch.object(fixture.sys, 'platform', 'linux'), patch.object(fixture.subprocess, 'run') as run:
            for key in env:
                with self.subTest(key=key), patch.dict(os.environ, {**env, key: ''}, clear=True):
                    with self.assertRaisesRegex(fixture.nr.Rejected, 'opt-in-required'):
                        fixture.run()
            run.assert_not_called()

    def test_real_transaction_and_projected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = fixture.Store(Path(tmp))

            def inspect(target, shadow):
                legacy = fixture.nr.decode((store.config / 'legacy.yaml').read_bytes())
                routers = legacy['http']['routers']
                self.assertEqual(set(routers), set(fixture.nr.guards()) |
                                 (set(fixture.nr.SELECTORS) if target == 'old' else set()))
                self.assertNotIn('certResolver', str(legacy))
                self.assertEqual((store.config / 'managed.yaml').exists(), shadow == 'managed')
                self.assertTrue(store.fenced())

            self.assertEqual(fixture.exercise(store, inspect), EXPECTED)

    def test_access_drift_prevents_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = fixture.Store(Path(tmp))

            def drift(target, shadow):
                if shadow == 'managed':
                    (store.config / 'access.yaml').write_bytes(b'{}')

            with self.assertRaisesRegex(fixture.nr.Rejected, 'writer-fence-required'):
                fixture.exercise(store, drift)
            self.assertEqual(store.read_route(), fixture.BEFORE)

    def test_failed_probe_removes_only_owned_containers_and_tempdir(self):
        calls = []
        ids = iter(['proxy-id', 'backend-id'])
        directory = tempfile.TemporaryDirectory()

        def fake(command, **kwargs):
            calls.append(command[4:])
            if 'exec' in command:
                raise RuntimeError('probe failed')
            return fixture.subprocess.CompletedProcess(
                command, 0, stdout=next(ids) if 'create' in command else '')

        with patch.object(fixture, 'enabled', return_value=True), \
                patch.object(fixture.tempfile, 'TemporaryDirectory', return_value=directory), \
                patch.object(fixture.subprocess, 'run', side_effect=fake):
            with self.assertRaisesRegex(RuntimeError, 'probe failed'):
                fixture.run()
        self.assertEqual(calls[-2:], [['rm', '-fv', 'backend-id'], ['rm', '-fv', 'proxy-id']])
        self.assertIn('--network=none', calls[0])
        self.assertIn('--network=container:proxy-id', calls[2])
        mount = calls[0][calls[0].index('--mount') + 1]
        self.assertTrue(mount.endswith(',dst=/dynamic,readonly'))
        self.assertFalse(Path(directory.name).exists())


@unittest.skipUnless(os.getenv(fixture.OPT_IN) == 'true', 'opt-in GitHub Ubuntu Docker test')
class NativeRouteTest(unittest.TestCase):
    def test_traefik_old_managed_old(self):
        self.assertEqual(fixture.run(), EXPECTED)


if __name__ == '__main__':
    unittest.main()
