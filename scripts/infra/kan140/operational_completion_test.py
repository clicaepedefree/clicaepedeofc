"""Offline doubles only: no Docker, panel login or filesystem observations."""
import copy
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import maintenance_fence as m
import operational_completion as c
import operational_exercise as e
import operational_host as h


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.owner = 'a' * 32
        self.source = '{}'
        self.runtime = SimpleNamespace(ROOT=Path('/etc/clicaepede/kan140'))
        self.record = dict(type='compose', projectName='clica-qa', name='evolution-qa',
                           enabled=False, source=dict(type='inline', content=self.source))
        self.api = SimpleNamespace(call=self.call)
        self.docker = SimpleNamespace(run=lambda *a: SimpleNamespace(stdout=json.dumps(dict(
            calls_paused=True, webhook_paused=True, provider_state='open')).encode()))
        self.pins = m.Pins('lock', 'b'*64, 'c'*64, tuple((n, 'd'*64) for n in m.TIMERS))
        self.scope = e.ExerciseScope(self.owner, self.pins, h.HostPins('b'*64, (), ()))
        self.verification = m.Verification(self.owner, m.sha(m.guard_bytes(self.owner)), 'revision', 'c'*64)
        self.proof = m.SuccessProof(self.verification, 'maintenance-exercise-' + self.owner)
        self.records = {role: dict(service=dict(ID=identity, Spec=dict(marker=role), Version=dict(Index=1)),
                                  container_id='container-'+role) for role, identity in c.SERVICE_IDS.items()}
        self.baseline = patch.object(c.managed, 'baseline', side_effect=lambda d: ({}, copy.deepcopy(self.records)))
        self.baseline.start()
        self.addCleanup(self.baseline.stop)
        self.reads = {}
        self.completion = c.Completion(self.docker, self.runtime, self.api, self.read,
                                      owner=self.owner, source_sha256=m.sha(self.source.encode()), guard_sha256=m.sha(b'guards'),
                                      deadline_check=lambda: True, exists=lambda path: False)
        self.fixed = patch.object(self.completion, '_fixed')
        self.fixed.start()
        self.addCleanup(self.fixed.stop)

    def call(self, operation, payload):
        return self.record if operation == 'inspectComposeService' else [dict(
            projectName='clica-qa', serviceName='evolution-qa', status='success')]

    def read(self, path):
        return self.reads[str(path)]

    def ready(self):
        baseline = self.completion.capture()
        result = self.completion.exercise(self.scope, self.verification)
        self.completion.evidence_reader = lambda: dict(exercise=dict(
            stage='exercise-completed', owner=self.owner, scope=self.scope.scope,
            completion=asdict(result)), pins=json.loads(m.encode(asdict(self.scope.host_pins))))
        return baseline, result

    def test_success_is_legacy_exercise_only(self):
        before, final = self.ready()
        self.assertFalse(before['production_cutover'])
        self.assertEqual(final.baseline_sha256, final.final_sha256)
        self.assertTrue(self.completion(self.proof))

    def test_missing_durable_reference_rejects(self):
        self.completion.capture()
        with self.assertRaisesRegex(m.Rejected, 'durable-reference-required'):
            self.completion(self.proof)

    def test_foreign_reference_rejects(self):
        self.ready()
        self.completion.evidence_reader = lambda: dict(exercise=dict(stage='different'))
        with self.assertRaisesRegex(m.Rejected, 'durable-reference-invalid'):
            self.completion(self.proof)

    def test_spec_drift_rejects(self):
        self.ready()
        self.records['redis']['service']['Spec']['marker'] = 'changed'
        with self.assertRaisesRegex(m.Rejected, 'legacy-spec-changed'):
            self.completion(self.proof)

    def test_legitimate_task_version_change_preserves_full_spec(self):
        self.ready()
        self.records['evolution']['service']['Version']['Index'] = 2000
        self.records['evolution']['container_id'] = 'fresh-task'
        self.assertTrue(self.completion(self.proof))

    def test_service_identity_drift_rejects(self):
        self.ready()
        self.records['redis']['service']['ID'] = 'foreign'
        with self.assertRaisesRegex(m.Rejected, 'service-id-drift'):
            self.completion(self.proof)

    def test_call_autoreply_rejects(self):
        self.ready()
        self.docker.run = lambda *a: SimpleNamespace(stdout=b'{"calls_paused":false}')
        with self.assertRaisesRegex(m.Rejected, 'bot-not-silent'):
            self.completion(self.proof)

    def test_capture_cannot_be_rebased(self):
        self.completion.capture()
        with self.assertRaisesRegex(m.Rejected, 'single-use'):
            self.completion.capture()

    def test_foreign_owner_rejects_before_read(self):
        self.ready()
        proof = m.SuccessProof(m.Verification('e'*32, self.verification.guard_sha256, 'r', 'c'*64), self.proof.completion_id)
        with self.assertRaisesRegex(m.Rejected, 'proof-scope'):
            self.completion(proof)

    def test_different_journal_revision_rejects(self):
        self.ready()
        v = self.verification
        proof = m.SuccessProof(m.Verification(v.owner, v.guard_sha256, 'foreign', v.writer_scope_sha256), self.proof.completion_id)
        with self.assertRaisesRegex(m.Rejected, 'durable-reference-invalid'):
            self.completion(proof)

    def test_different_writer_scope_rejects(self):
        self.ready()
        v = self.verification
        proof = m.SuccessProof(m.Verification(v.owner, v.guard_sha256, v.journal_revision, 'f'*64), self.proof.completion_id)
        with self.assertRaisesRegex(m.Rejected, 'durable-reference-invalid'):
            self.completion(proof)

    def test_migration_scope_not_accepted_as_exercise(self):
        self.ready()
        actual = self.completion.evidence_reader()
        actual['exercise']['completion']['scope'] = 'MIGRATION'
        self.completion.evidence_reader = lambda: actual
        with self.assertRaisesRegex(m.Rejected, 'durable-reference-invalid'):
            self.completion(self.proof)

    def test_host_pins_bound_when_supplied(self):
        self.ready()
        self.assertTrue(self.completion(self.proof, self.scope.host_pins))
        wrong = h.HostPins('f'*64, (), ())
        with self.assertRaisesRegex(m.Rejected, 'host-pins-mismatch'):
            self.completion(self.proof, wrong)

    def test_actual_fixed_reader_rejects_enabled_fixture(self):
        self.fixed.stop()
        self.reads = {str(self.runtime.ROOT/'compose.json'): b'compose',
                      str(Path('/etc/easypanel/traefik/config/kan131-qa.yaml')): b'legacy',
                      str(Path('/etc/easypanel/traefik/config/custom.yaml')): b'guards'}
        with patch.object(c, 'COMPOSE_SHA', m.sha(b'compose')), patch.object(c, 'LEGACY_SHA', m.sha(b'legacy')):
            self.completion._fixed()
            with patch.dict(self.reads, {str(Path('/etc/easypanel/traefik/config/custom.yaml')): b'other'}):
                with self.assertRaisesRegex(m.Rejected, 'fixed-source-drift'):
                    self.completion._fixed()
            self.record['enabled'] = True
            with self.assertRaisesRegex(m.Rejected, 'fixture-not-disabled'):
                self.completion._fixed()


if __name__ == '__main__':
    unittest.main()
