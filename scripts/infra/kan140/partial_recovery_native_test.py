"""Guard regressions only; these tests never access Docker or native storage."""
import argparse
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import partial_recovery_native as native


class NativeGuardsTests(TestCase):
    def test_timed_out_create_absent_now_cannot_report_clean_when_it_arrives_late(self):
        class LateDocker:
            late = False
            def names(self, kind):
                return ['synthetic-late'] if self.late else []
            def run(self, *args):
                raise AssertionError('No removal before identity is known')
        docker = LateDocker()
        row = {'kind': 'volume', 'name': 'synthetic-late', 'create_ack': False}
        saved = []
        with self.assertRaisesRegex(RuntimeError, 'create-outcome-unresolved'):
            native.cleanup_resource(docker, row,
                lambda value: self.fail('Unknown object inspected'),
                lambda: saved.append(dict(row)))
        docker.late = True
        self.assertEqual(docker.names('volume'), ['synthetic-late'])
        self.assertTrue(saved[-1]['cleanup_ambiguous'])
        self.assertNotIn('removed', row)

    def arguments(self, **overrides):
        values = dict(repo=Path('/checkout'), base=native.BASE,
                      image='busybox@sha256:' + 'a' * 64,
                      exclusive_disposable_daemon=True,
                      reviewed_full_spec_transport=True)
        values.update(overrides)
        return argparse.Namespace(**values)

    def reject_without_io(self, args, env, message):
        with patch.object(native.sys, 'platform', 'linux'), \
                patch.object(os, 'geteuid', return_value=0, create=True), \
                patch.dict(os.environ, env, clear=True), \
                patch.object(native.subprocess, 'run', side_effect=AssertionError('Docker attempted')), \
                patch.object(native, 'trusted', side_effect=AssertionError('Filesystem attempted')):
            with self.assertRaisesRegex(RuntimeError, message):
                native.run(args)

    def test_missing_ci_or_explicit_optin_rejects_before_io(self):
        for env in ({}, {'GITHUB_ACTIONS': 'true'}, {'KAN140_PARTIAL183_NATIVE': 'true'}):
            with self.subTest(env=env):
                self.reject_without_io(self.arguments(), env, 'disposable-ci-explicit-review-required')

    def test_unreviewed_or_shared_daemon_rejects_before_io(self):
        env = {'GITHUB_ACTIONS': 'true', 'KAN140_PARTIAL183_NATIVE': 'true'}
        for flag in ('exclusive_disposable_daemon', 'reviewed_full_spec_transport'):
            with self.subTest(flag=flag):
                self.reject_without_io(self.arguments(**{flag: False}), env,
                                       'disposable-ci-explicit-review-required')

    def test_unpinned_image_rejects_before_io(self):
        self.reject_without_io(self.arguments(image='busybox:latest'),
                               {'GITHUB_ACTIONS': 'true', 'KAN140_PARTIAL183_NATIVE': 'true'},
                               'pinned-image-required')

    def test_other_base_rejects_before_io(self):
        self.reject_without_io(self.arguments(base=Path('/etc/clicaepede/kan140')),
                               {'GITHUB_ACTIONS': 'true', 'KAN140_PARTIAL183_NATIVE': 'true'},
                               'private-ci-base-required')
