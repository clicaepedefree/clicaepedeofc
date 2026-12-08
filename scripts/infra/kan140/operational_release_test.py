"""Synthetic contracts ONLY. No production collector, host proof, SSH or live I/O."""
import copy
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
import maintenance_fence as m
from maintenance_fence_test import Harness
from operational_release import TwoPhaseRelease


class SyntheticJournal:
    def __init__(self, h):
        self.h, self.value, self.fail = h, None, None

    def read(self):
        return copy.deepcopy(self.value)

    def write(self, expected, value):
        assert self.h.external.lock is True
        assert expected == self.value
        self.value = copy.deepcopy(value)
        self.h.events.append(value['stage'])
        if value['stage'] == self.fail:
            raise RuntimeError('synthetic fsync interruption')


class SyntheticLock:
    def __init__(self, h):
        self.h = h

    def held(self):
        return self.h.external.lock

    @contextmanager
    def acquire(self, timeout):
        assert timeout == 1 and not self.held()
        self.h.external.lock = True
        self.h.events.append('lock-acquired')
        try:
            yield
        finally:
            self.h.external.lock = False
            self.h.events.append('lock-released')


class SyntheticExtra:
    def __init__(self, h):
        self.h = h
        self.entry = m.Entry(b'synthetic reviewed owner-specific deny', 'evo-r1', 0, 0, 0o644)

    def read(self, path):
        return self.entry

    def delete(self, path, expected):
        assert self.h.external.lock is True and self.entry == expected
        self.h.events.append('evo-delete')
        self.entry = None


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.h = h = Harness()
        h.fence.arm()
        h.external.authorized = True
        self.proof = h.success()
        self.journal, self.lock, self.extra = SyntheticJournal(h), SyntheticLock(h), SyntheticExtra(h)
        self.jobs, self.starts, self.fail_start = 0, [], False
        self.completion = True
        self.reader_override = None
        self.now = 0.0
        self.release = self.new()
        h.events.clear()

    def new(self):
        return TwoPhaseRelease(self.h.fence, self.extra,
            '/etc/easypanel/traefik/config/synthetic-evo-deny.yaml', self.extra.entry,
            self.check_completion, self.journal, self.lock, self.read, self.start_timer,
            sleep=self.sleep, clock=lambda: self.now, wait_seconds=0.4)

    def check_completion(self, proof):
        assert self.lock.held() is True and proof == self.proof
        self.h.events.append('completion')
        return self.completion

    def read(self):
        self.h.events.append('read-locked' if self.lock.held() else 'read-unlocked')
        if self.jobs:
            assert not self.lock.held(), 'jobs must never wait while backup.lock is held'
            self.jobs -= 1
            raise m.Rejected('service-not-idle')
        return self.reader_override or self.h.timers.snapshot()

    def sleep(self, seconds):
        assert not self.lock.held() and 0 < seconds <= 0.1
        self.now += seconds
        self.h.events.append('wait-outside-lock')

    def start_timer(self, action, name):
        assert not self.lock.held()
        assert action == 'start' and name in m.TIMERS and 'whatsapp' not in name
        assert self.journal.value['start_intent'] == name
        self.starts.append(name)
        self.h.events.append('start:' + name)
        i = m.TIMERS.index(name)
        states = list(self.h.timers.states)
        states[i] = replace(states[i], active=True)
        self.h.timers.states = tuple(states)
        self.jobs = 1  # Synthetic Persistent dispatch completes only outside lock.
        if self.fail_start:
            raise TimeoutError('daemon outcome ambiguous')

    def commit(self):
        self.release.commit(self.proof)
        self.assertTrue(self.lock.held())
        self.h.external.lock = False
        self.h.events.append('operator-lock-released')

    def test_order_original_active_only_no_whatsapp_and_forensics(self):
        self.commit()
        frozen_fence_files = copy.deepcopy(self.h.store.files)
        self.release.restore()
        self.assertEqual(self.h.store.files, frozen_fence_files)
        events = self.h.events
        ordered = ['completion', 'guard-delete-intent', 'two-phase-release-intent',
                   'evo-delete', 'guard-delete', 'maintenance-committed-timer-restore-pending',
                   'operator-lock-released', 'timer-start-intent', 'start:' + m.TIMERS[0], 'released']
        indices = [events.index(e) for e in ordered]
        self.assertEqual(indices, sorted(indices))
        self.assertEqual(self.starts, [s.name for s in self.h.original if s.active])
        self.assertEqual(len(set(self.starts)), len(self.starts))
        self.assertEqual(self.h.timers.states, self.h.original)
        self.assertIn('wait-outside-lock', events)
        self.assertIn(m.JOURNAL, self.h.store.files)
        plan = self.journal.value
        self.assertEqual(plan['stage'], 'released')
        self.assertEqual(plan['admin']['data_hex'], self.h.fence.guard.hex())
        self.assertEqual(plan['evo']['revision'], 'evo-r1')
        self.assertEqual(plan['original'], [s.__dict__ for s in self.h.original])
        with self.assertRaises(m.Rejected):
            self.release.restore()

    def test_jobs_wait_bounded_outside_lock(self):
        self.commit()
        self.jobs = 99
        with self.assertRaises(m.Rejected):
            self.release.restore()
        self.assertEqual(self.starts, [])
        self.assertEqual(self.h.events.count('wait-outside-lock'), 4)
        self.assertNotIn('lock-acquired', self.h.events)

    def test_realistic_multisecond_persistent_job_uses_deadline_not_twenty_polls(self):
        self.release.wait_seconds = 120
        self.commit()
        self.jobs = 75
        self.release.restore()
        self.assertGreaterEqual(self.now,7.5)
        self.assertLess(self.now,120)
        self.assertEqual(self.journal.value['stage'],'released')

    def test_ambiguous_start_no_replay_same_or_new_instance(self):
        other = self.new()
        self.commit()
        self.fail_start = True
        for release in (self.release, self.release, other):
            with self.assertRaises(m.Rejected):
                release.restore()
        self.assertEqual(self.starts, [m.TIMERS[0]])
        self.assertEqual(self.journal.value['start_intent'], m.TIMERS[0])
        self.h.external.lock = True
        with self.assertRaises(m.Rejected):
            other.commit(self.proof)

    def test_guard_delete_partial_keeps_admin_and_blocks_old_release(self):
        self.journal.fail = 'guard-delete-intent'
        # Fail AFTER deleting Evo and recording the first progress checkpoint.
        write = self.journal.write
        def fail_progress(expected, value):
            if not value['deleted']:
                saved, self.journal.fail = self.journal.fail, None
                write(expected, value)
                self.journal.fail = saved
            else:
                write(expected, value)
        self.journal.write = fail_progress
        with self.assertRaises(m.Rejected):
            self.release.commit(self.proof)
        self.assertIsNone(self.extra.entry)
        self.assertIn(m.GUARD, self.h.store.files)
        self.assertEqual(self.starts, [])
        self.assertEqual(self.journal.value['deleted'], ['evo'])
        with self.assertRaises(m.Rejected):
            self.h.fence.release(self.proof)

    def test_literal_completion_and_matching_authorization_required(self):
        for value in (1, {}, None):
            with self.subTest(completion=value):
                self.setUp()
                self.completion = value
                with self.assertRaises(m.Rejected):
                    self.release.commit(self.proof)
                self.assertIsNone(self.journal.value)
                self.assertIsNotNone(self.extra.entry)
        self.setUp()
        self.h.external.authorize_release = lambda p: m.ReleaseAuthorization(replace(p, completion_id='other'))
        with self.assertRaises(m.Rejected):
            self.release.commit(self.proof)
        self.assertIsNone(self.journal.value)

    def test_pin_wa_state_and_boolean_snapshot_rejected(self):
        for mode in ('pin', 'wa', 'boolean', 'active'):
            with self.subTest(mode=mode):
                self.setUp()
                self.commit()
                snapshot = self.h.timers.snapshot()
                if mode == 'pin':
                    snapshot = replace(snapshot, states=(replace(snapshot.states[0], pin='f'*64),) + snapshot.states[1:])
                elif mode == 'wa':
                    snapshot = replace(snapshot, whatsapp_timer_off=False)
                elif mode == 'active':
                    snapshot = replace(snapshot, states=(replace(snapshot.states[0], active=True),) + snapshot.states[1:])
                else:
                    snapshot = True
                self.reader_override = snapshot
                with self.assertRaises(m.Rejected):
                    self.release.restore()
                self.assertEqual(self.starts, [])

    def test_restore_under_lock_and_invalid_plan_rejected(self):
        with self.assertRaises(m.Rejected):
            TwoPhaseRelease(self.h.fence, self.extra, m.GUARD, self.extra.entry,
                self.check_completion, self.journal, self.lock, self.read, self.start_timer)
        self.release.commit(self.proof)
        with self.assertRaises(m.Rejected):
            self.release.restore()
        self.assertEqual(self.starts, [])

    def test_durable_initial_intent_failure_deletes_nothing(self):
        self.journal.fail = 'guard-delete-intent'
        with self.assertRaises(m.Rejected):
            self.release.commit(self.proof)
        self.assertIn(m.GUARD, self.h.store.files)
        self.assertIsNotNone(self.extra.entry)
        self.assertEqual(self.journal.value['stage'], 'guard-delete-intent')
        with self.assertRaises(m.Rejected):
            self.release.commit(self.proof)

    def test_checkpoint_interruption_after_start_never_replays(self):
        self.commit()
        self.journal.fail = 'timer-start-confirmed'
        with self.assertRaises(m.Rejected):
            self.release.restore()
        with self.assertRaises(m.Rejected):
            self.release.restore()
        self.assertEqual(self.starts, [m.TIMERS[0]])
        self.assertEqual(self.journal.value['started'], [m.TIMERS[0]])

    def test_stale_proof_cannot_remove_guards(self):
        stale = replace(self.proof, verification=replace(self.proof.verification,
                                                        journal_revision='stale'))
        with self.assertRaises(m.Rejected):
            self.release.commit(stale)
        self.assertIsNone(self.journal.value)
        self.assertIn(m.GUARD, self.h.store.files)


if __name__ == '__main__':
    unittest.main()
