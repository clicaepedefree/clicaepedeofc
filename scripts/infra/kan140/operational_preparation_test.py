"""Offline PREP tests; no real service, credential, host or journal access."""

from dataclasses import dataclass, replace
import json
import unittest

import maintenance_fence as m
from maintenance_timers_test import Host
import operational_host as h
import operational_preparation as p


@dataclass(frozen=True)
class Scope:
    owner: str
    pins: m.Pins
    label: str = 'fixture-preparation'


class Fixture:
    def __init__(self):
        self.host = Host()
        self.pins = m.Pins('fixture-lock', 'a' * 64, 'b' * 64, self.host.approved)
        self.owner = 'c' * 32
        self.scope = Scope(self.owner, self.pins)
        self.boot = 'fixture-boot'
        self.host_rows = tuple((u, 'active', 'waiting' if u.endswith('.timer') else 'running')
                               for u in h.HOST_UNITS)
        self.entry = None
        self.history = []
        self.events = []
        self.held = False
        self.now = 0
        self.before_count = 0
        self.effect = self.on_write = self.on_capture = self.on_eligible = None
        self.fail_write = self.fail_after_write = None
        self.captures = self.strict_reads = 0
        self.prep = self.make()

    def make(self, **changes):
        args = dict(scope=self.scope, pins=self.pins, owner=self.owner, boot_id=self.boot,
                    host_capture=lambda: self.host_rows, capture_timer=self.capture,
                    strict_read=self.strict, journal_read=lambda: self.entry,
                    journal_write=self.write, runner=self.stop, eligibility=self.eligible,
                    lock=type('Lock', (), {'held': lambda _: self.held})(),
                    before_effect=self.before, clock=lambda: self.now, sleep=self.sleep,
                    deadline=1, poll_seconds=0.1)
        args.update(changes)
        return p.Preparation(**args)

    def eligible(self, original):
        self.events.append(('eligible', original))
        if original is not None:
            assert original is self.prep.original
        if self.on_eligible:
            return self.on_eligible(original)
        return True

    def before(self):
        self.before_count += 1
        assert not self.held
        assert 'stop-intent' in json.loads(self.entry.data)['progress']
        self.events.append(('before-effect', None))

    def capture(self):
        assert not self.held
        self.captures += 1
        if self.on_capture:
            self.on_capture()
        return self.host.reader.capture()

    def strict(self):
        self.strict_reads += 1
        return self.host.reader.read()

    def write(self, expected, raw):
        assert not self.held
        assert self.entry == expected
        record = json.loads(raw)
        self.events.append(('write', record['stage']))
        if self.on_write:
            self.on_write(record)
        index = len(self.history)
        if index == self.fail_write:
            raise m.Rejected('fixture-write-crash')
        # Simulate a root CAS wrapper holding the lock ONLY for the write.
        self.held = True
        self.entry = m.Entry(raw, str(index + 1), 0, 0, 0o600)
        self.history.append(record)
        self.held = False
        if index == self.fail_after_write:
            raise m.Rejected('fixture-write-outcome-unknown')
        return self.entry

    def stop(self, action, unit):
        assert not self.held and self.before_count == 1
        assert action == 'stop' and unit in m.TIMERS
        assert json.loads(self.entry.data)['progress'][m.TIMERS.index(unit)] == 'stop-intent'
        self.events.append(('stop', unit))
        self.host.commands.append((action, unit))
        if self.effect:
            return self.effect(unit)
        self.host.set_active(unit, False)

    def sleep(self, seconds):
        assert not self.held
        self.now += seconds
        self.events.append(('sleep', seconds))


class PreparationTests(unittest.TestCase):
    def test_group_intents_precede_single_effect_and_partial_result_never_replays(self):
        from unittest.mock import Mock
        for outcome in ('partial', 'timeout', 'success'):
            with self.subTest(outcome=outcome):
                f = Fixture()
                f.host.set_active(m.TIMERS[1], False)
                expected = tuple(n for n in m.TIMERS if n != m.TIMERS[1])
                def stop(units):
                    self.assertEqual(units, expected)
                    self.assertFalse(f.held)
                    self.assertEqual(f.before_count, 1)
                    self.assertEqual(f.history[-1]['progress'], [
                        'stop-intent' if n in expected else 'original-inactive' for n in m.TIMERS])
                    for unit in units:
                        f.host.set_active(unit, False)
                        if outcome == 'partial':
                            return
                        if outcome == 'timeout':
                            raise TimeoutError()
                runner = Mock()
                runner.stop_group.side_effect = stop
                f.prep = f.make(runner=runner, group_stop=True)
                if outcome == 'success':
                    proof = f.prep.run()
                    self.assertFalse(proof.original[1].active)
                    self.assertEqual(f.history[-1]['progress'].count('stop-confirmed'), len(expected))
                else:
                    with self.assertRaises(m.Rejected):
                        f.prep.run()
                    with self.assertRaises(m.Rejected):
                        f.prep.run()
                    self.assertEqual(f.history[-1]['progress'].count('stop-intent'), len(expected))
                runner.stop_group.assert_called_once_with(expected)
                runner.assert_not_called()

    def test_real_originals_intents_confirmations_and_full_reference(self):
        f = Fixture()
        f.host.set_active(m.TIMERS[1], False)
        proof = f.prep.run()
        self.assertEqual(proof.original, f.prep.original)
        self.assertEqual(proof.host_original, f.host_rows)
        self.assertFalse(proof.original[1].active)
        self.assertEqual(f.host.commands, [('stop', n) for n in m.TIMERS if n != m.TIMERS[1]])
        self.assertEqual(f.before_count, 1)
        self.assertTrue(f.prep.attempted)
        record = json.loads(f.entry.data)
        self.assertEqual(record['stage'], 'prepared')
        self.assertEqual(record['progress'][1], 'original-inactive')
        self.assertEqual(proof.journal_sha256, m.sha(f.entry.data))
        self.assertEqual(proof.journal_revision, f.entry.revision)
        self.assertEqual(p.reference(proof), json.loads(m.encode(p.reference(proof))))
        self.assertEqual(set(p.reference(proof)), set(proof.__dataclass_fields__))
        self.assertEqual(p.reference(proof)['pins']['timer_sha256'][0], list(f.host.approved[0]))
        first_stop = next(i for i, event in enumerate(f.events) if event[0] == 'stop')
        self.assertIn(('before-effect', None), f.events[:first_stop])
        for event in f.history:
            self.assertEqual(event['original'], record['original'])
            self.assertEqual(event['host_original'], record['host_original'])
        self.assertIs(f.prep.authenticate(proof), proof)

    def test_all_originally_inactive_still_durably_prepared_without_stop(self):
        f = Fixture()
        for unit in m.TIMERS:
            f.host.set_active(unit, False)
        proof = f.prep.run()
        self.assertFalse(any(s.active for s in proof.original))
        self.assertEqual(f.host.commands, [])
        self.assertEqual(f.before_count, 0)
        self.assertFalse(f.prep.attempted)

    def test_busy_capture_and_race_before_stop_drain_read_only(self):
        for queued in (False, True):
            with self.subTest(queued=queued):
                f = Fixture()
                service = f.host.rows['kan133-backup.service']
                service.update(Job='19' if queued else '0', ActiveState='inactive' if queued else 'active',
                               SubState='dead' if queued else 'running')
                f.host.rows[m.TIMERS[0]]['SubState'] = 'running'
                def capture():
                    if f.now >= 0.2:
                        service.update(Job='0', ActiveState='inactive', SubState='dead')
                f.on_capture = capture
                proof = f.prep.run()
                self.assertTrue(proof.original[0].active)
                self.assertGreaterEqual(f.now, 0.2)
                self.assertEqual(len(f.host.commands), 6)
                self.assertGreaterEqual(f.strict_reads, 2)

    def test_capture_stop_race_new_queued_work_is_drained_not_retried(self):
        f = Fixture()
        def effect(unit):
            f.host.set_active(unit, False)
            if unit == m.TIMERS[0]:
                f.host.rows['kan133-backup.service']['Job'] = '11'
        f.effect = effect
        def capture():
            if f.now >= 0.1:
                f.host.rows['kan133-backup.service']['Job'] = '0'
        f.on_capture = capture
        f.prep.run()
        self.assertEqual(len(f.host.commands), 6)
        self.assertGreaterEqual(f.now, 0.1)

    def test_drain_is_bounded_and_never_stops_services(self):
        f = Fixture()
        f.host.rows['kan133-backup.service']['Job'] = '11'
        with self.assertRaisesRegex(m.Rejected, 'preparation-deadline'):
            f.prep.run()
        self.assertEqual(len(f.host.commands), 6)
        self.assertEqual(f.strict_reads, 0)
        self.assertTrue(all(unit.endswith('.timer') for _, unit in f.host.commands))
        self.assertNotEqual(json.loads(f.entry.data)['stage'], 'prepared')
        with self.assertRaises(m.Rejected):
            f.prep.run()
        self.assertEqual(len(f.host.commands), 6)

    def test_unknown_stop_preserves_intent_and_poison_prevents_any_replay(self):
        for after_effect in (False, True):
            f = Fixture()
            def effect(unit):
                if after_effect:
                    f.host.set_active(unit, False)
                raise m.Rejected('fixture-unknown-stop')
            f.effect = effect
            with self.assertRaisesRegex(m.Rejected, 'fixture-unknown-stop'):
                f.prep.run()
            self.assertEqual(json.loads(f.entry.data)['progress'][0], 'stop-intent')
            self.assertEqual(f.before_count, 1)
            self.assertTrue(f.prep.attempted)
            with self.assertRaises(m.Rejected):
                f.prep.run()
            self.assertEqual(len(f.host.commands), 1)
            new = f.make()
            with self.assertRaisesRegex(m.Rejected, 'existing-journal'):
                new.run()
            self.assertEqual(len(f.host.commands), 1)

    def test_partial_failure_preserves_all_originals_and_prior_confirmation(self):
        f = Fixture()
        def effect(unit):
            if unit == m.TIMERS[2]:
                raise m.Rejected('fixture-third-stop-unknown')
            f.host.set_active(unit, False)
        f.effect = effect
        with self.assertRaises(m.Rejected):
            f.prep.run()
        record = json.loads(f.entry.data)
        self.assertEqual(record['progress'][:3], ['stop-confirmed', 'stop-confirmed', 'stop-intent'])
        self.assertTrue(all(s['active'] for s in record['original']))
        self.assertEqual(len(f.host.commands), 3)

    def test_crash_before_and_after_durable_intent_never_replays(self):
        for index, after in ((0, False), (0, True), (1, False), (1, True), (2, False), (2, True)):
            with self.subTest(index=index, after=after):
                f = Fixture()
                if after:
                    f.fail_after_write = index
                else:
                    f.fail_write = index
                with self.assertRaises(m.Rejected):
                    f.prep.run()
                commands = list(f.host.commands)
                with self.assertRaises(m.Rejected):
                    f.prep.run()
                self.assertEqual(f.host.commands, commands)
                if index < 2:
                    self.assertEqual(commands, [])
                if f.entry is not None:
                    new = f.make()
                    with self.assertRaises(m.Rejected):
                        new.run()

    def test_before_effect_failure_leaves_intent_and_never_stops(self):
        f = Fixture()
        def before():
            raise m.Rejected('fixture-tracking-failed')
        f.prep.before_effect = before
        with self.assertRaises(m.Rejected):
            f.prep.run()
        self.assertTrue(f.prep.attempted)
        self.assertEqual(f.host.commands, [])
        self.assertEqual(json.loads(f.entry.data)['progress'][0], 'stop-intent')

    def test_foreign_root_job_eligibility_rejection_propagates(self):
        for phase in ('initial', 'after-intent', 'draining'):
            f = Fixture()
            def eligible(original):
                record = json.loads(f.entry.data) if f.entry else None
                if (phase == 'initial' or
                    phase == 'after-intent' and record and 'stop-intent' in record['progress'] or
                    phase == 'draining' and len(f.host.commands) == 6):
                    raise m.Rejected('fixture-foreign-root-job')
                return True
            f.on_eligible = eligible
            with self.assertRaisesRegex(m.Rejected, '^fixture-foreign-root-job$'):
                f.prep.run()
            self.assertEqual(len(f.host.commands), 6 if phase == 'draining' else 0)
            self.assertTrue(f.prep.failed)

    def test_non_true_eligibility_lock_held_and_bad_snapshots_refuse(self):
        for value in (False, None, 1, 'true'):
            f = Fixture()
            f.on_eligible = lambda _: value
            with self.assertRaises(m.Rejected):
                f.prep.run()
            self.assertEqual(f.host.commands, [])
        f = Fixture()
        f.held = True
        with self.assertRaisesRegex(m.Rejected, 'backup-lock-held'):
            f.prep.run()
        self.assertIsNone(f.entry)

    def test_lock_becoming_held_at_tracking_blocks_stop(self):
        f = Fixture()
        def before():
            f.before()
            f.held = True
        f.prep.before_effect = before
        with self.assertRaisesRegex(m.Rejected, 'backup-lock-held'):
            f.prep.run()
        self.assertEqual(f.host.commands, [])

    def test_stop_must_freshly_confirm_inactive(self):
        f = Fixture()
        f.effect = lambda unit: None
        with self.assertRaisesRegex(m.Rejected, 'stop-unconfirmed'):
            f.prep.run()
        self.assertEqual(len(f.host.commands), 1)
        self.assertEqual(json.loads(f.entry.data)['progress'][0], 'stop-intent')

    def test_originally_inactive_reactivation_cannot_be_silently_stopped(self):
        f = Fixture()
        f.host.set_active(m.TIMERS[-1], False)
        def effect(unit):
            f.host.set_active(unit, False)
            f.host.set_active(m.TIMERS[-1], True)
        f.effect = effect
        with self.assertRaisesRegex(m.Rejected, 'timer-reactivated'):
            f.prep.run()
        self.assertNotIn(('stop', m.TIMERS[-1]), f.host.commands)

    def test_strict_read_race_does_not_publish_prepared(self):
        f = Fixture()
        def strict():
            f.host.rows['kan133-backup.service']['Job'] = '9'
            return f.strict()
        f.prep.strict_read = strict
        with self.assertRaises(m.Rejected):
            f.prep.run()
        self.assertNotEqual(json.loads(f.entry.data)['stage'], 'prepared')

    def test_authentication_after_host_pause_uses_no_prep_gate_or_host_capture(self):
        f = Fixture()
        proof = f.prep.run()
        writes = len(f.history)
        def forbidden(*args):
            raise AssertionError('PREP-only callback after host pause')
        f.prep.eligibility = f.prep.host_capture = f.prep.capture_timer = forbidden
        f.held = True
        f.host_rows = tuple((u, 'inactive', 'dead') for u in h.HOST_UNITS)
        self.assertIs(f.prep.authenticate(proof), proof)
        self.assertIs(f.prep.verify_reference(proof), proof)
        self.assertEqual(len(f.history), writes)

    def test_reference_survives_restore_but_paused_authentication_refuses(self):
        f = Fixture()
        proof = f.prep.run()
        f.host.set_active(m.TIMERS[0], True)
        f.host.rows['kan133-backup.service']['Job'] = '9'
        self.assertIs(f.prep.verify_reference(proof), proof)
        self.assertIs(f.prep.authenticate(proof, require_paused=False), proof)
        with self.assertRaises(m.Rejected):
            f.prep.authenticate(proof)

    def test_forged_dataclass_without_durable_journal_is_not_authorization(self):
        f = Fixture()
        original = tuple(p.OriginalTimer(n, pin, True) for n, pin in f.pins.timer_sha256)
        proof = p.Prepared(f.owner, f.pins, f.boot, original, f.host_rows, '1', 'd' * 64)
        with self.assertRaises(m.Rejected):
            f.prep.authenticate(proof)
        self.assertEqual(f.host.commands, [])

    def test_proof_journal_metadata_revision_progress_and_scope_tamper(self):
        changes = (
            lambda f, proof: replace(proof, owner='e' * 32),
            lambda f, proof: replace(proof, boot_id='foreign'),
            lambda f, proof: replace(proof, journal_revision='foreign'),
            lambda f, proof: replace(proof, journal_sha256='e' * 64),
            lambda f, proof: replace(proof, pins=replace(proof.pins, lock_id='foreign')),
            lambda f, proof: replace(proof, original=(replace(proof.original[0], active=False),) + proof.original[1:]),
            lambda f, proof: replace(proof, host_original=tuple((u, 'inactive', 'dead') for u in h.HOST_UNITS)),
        )
        for change in changes:
            f = Fixture()
            proof = f.prep.run()
            with self.assertRaises(m.Rejected):
                f.prep.verify_reference(change(f, proof))
        for field, value in (('uid', 1000), ('gid', 1000), ('mode', 0o644), ('revision', 'foreign')):
            f = Fixture()
            proof = f.prep.run()
            f.entry = replace(f.entry, **{field: value})
            with self.assertRaises(m.Rejected):
                f.prep.verify_reference(proof)
        for field, value in (('stage', 'stopping'), ('progress', ['stop-intent'] * 6),
                             ('scope', {'label': 'foreign'}), ('unexpected', True)):
            f = Fixture()
            proof = f.prep.run()
            record = json.loads(f.entry.data)
            record[field] = value
            f.entry = replace(f.entry, data=m.encode(record))
            # Even an attacker-supplied matching digest does not authenticate provenance.
            proof = replace(proof, journal_sha256=m.sha(f.entry.data))
            with self.assertRaises(m.Rejected):
                f.prep.verify_reference(proof)

    def test_fresh_controller_can_verify_only_exact_durable_provenance(self):
        f = Fixture()
        proof = f.prep.run()
        verifier = f.make()
        self.assertIs(verifier.verify_reference(proof), proof)
        self.assertIs(verifier.authenticate(proof), proof)
        other = f.make(boot_id='foreign-boot')
        with self.assertRaises(m.Rejected):
            other.verify_reference(proof)

    def test_host_drift_and_source_pin_drift_block(self):
        for change_host in (False, True):
            f = Fixture()
            def effect(unit):
                f.host.set_active(unit, False)
                if change_host:
                    f.host_rows = tuple((u, 'inactive', 'dead') for u in h.HOST_UNITS)
                else:
                    path = '/etc/systemd/system/' + m.TIMERS[0]
                    f.host.files[path] = replace(f.host.files[path], data=b'changed')
            f.effect = effect
            with self.assertRaises(m.Rejected):
                f.prep.run()
            self.assertNotEqual(json.loads(f.entry.data)['stage'], 'prepared')

    def test_bad_capture_shapes_flags_and_whatsapp_refuse_before_effect(self):
        for change in (
                lambda s: replace(s, states=list(s.states)),
                lambda s: replace(s, states=s.states[:-1]),
                lambda s: replace(s, worker_off=False),
                lambda s: replace(s, whatsapp_timer_off=False),
                lambda s: replace(s, states=(replace(s.states[0], active=1),) + s.states[1:]),
                lambda s: replace(s, states=(replace(s.states[0], idle=1),) + s.states[1:]),
                lambda s: replace(s, states=(replace(s.states[0], pin='e' * 64),) + s.states[1:])):
            f = Fixture()
            snap = f.host.reader.capture()
            f.prep.capture_timer = lambda: change(snap)
            with self.assertRaises(m.Rejected):
                f.prep.run()
            self.assertEqual(f.host.commands, [])
            self.assertIsNone(f.entry)

    def test_unconfirmed_write_or_revision_aba_never_stops(self):
        for kind in ('wrong-data', 'not-durable', 'unsafe-metadata', 'same-revision'):
            f = Fixture()
            def write(expected, raw):
                actual = f.write(expected, raw)
                if kind == 'wrong-data':
                    return replace(actual, data=b'{}')
                if kind == 'not-durable':
                    f.entry = None
                if kind == 'unsafe-metadata':
                    return replace(actual, uid=1000)
                if kind == 'same-revision' and expected is not None:
                    f.entry = replace(actual, revision=expected.revision)
                    return f.entry
                return actual
            f.prep.journal_write = write
            with self.assertRaises(m.Rejected):
                f.prep.run()
            self.assertEqual(f.host.commands, [])

    def test_authentication_detects_journal_race_during_current_read(self):
        f = Fixture()
        proof = f.prep.run()
        def strict():
            result = f.strict()
            f.entry = replace(f.entry, revision='changed-during-read')
            return result
        f.prep.strict_read = strict
        with self.assertRaises(m.Rejected):
            f.prep.authenticate(proof)

    def test_unknown_adapter_failure_is_static_and_never_replayed(self):
        f = Fixture()
        def effect(unit):
            raise OSError('fixture-private-adapter-detail')
        f.effect = effect
        with self.assertRaisesRegex(m.Rejected, '^preparation-adapter-failed-manual-reconcile$') as caught:
            f.prep.run()
        self.assertIs(type(caught.exception.__cause__), OSError)
        self.assertIsNotNone(caught.exception.__cause__.__traceback__)
        self.assertEqual(json.loads(f.entry.data)['progress'][0], 'stop-intent')
        with self.assertRaises(m.Rejected):
            f.prep.run()
        self.assertEqual(len(f.host.commands), 1)

    def test_unknown_adapter_cause_is_retained_without_stringification(self):
        class PrivateFailure(Exception):
            def __str__(self):
                raise AssertionError('must not stringify adapter exception')
        f = Fixture()
        error = PrivateFailure('PRIVATE adapter payload')
        f.prep.eligibility = lambda original: (_ for _ in ()).throw(error)
        with self.assertRaises(m.Rejected) as caught:
            f.prep.run()
        self.assertIs(caught.exception.__cause__, error)
        self.assertTrue(f.prep.failed)
        self.assertEqual(f.host.commands, [])

    def test_constructor_requires_explicit_runtime_adapters_and_valid_bounds(self):
        f = Fixture()
        for change in (dict(before_effect=None), dict(eligibility=None),
                       dict(scope=None), dict(owner='invalid'), dict(boot_id=''),
                       dict(deadline=float('inf')), dict(poll_seconds=0),
                       dict(pins=replace(f.pins, timer_sha256=())),
                       dict(journal_write=None), dict(lock=None)):
            with self.subTest(change=change):
                with self.assertRaises(m.Rejected):
                    f.make(**change)


if __name__ == '__main__':
    unittest.main()
