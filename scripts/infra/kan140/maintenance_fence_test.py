"""Offline contract doubles only: no production host/exclusion claims."""

from dataclasses import replace
import json
import unittest

import maintenance_fence as m


class Store:
    def __init__(self, events):
        self.events, self.files, self.serial = events, {}, 0
        self.fail_after = None
        self.before_write = None
        self.before_delete = None

    def read(self, path):
        assert path in (m.GUARD, m.JOURNAL)
        return self.files.get(path)

    def write(self, path, expected, data):
        if self.before_write:
            self.before_write(path)
        if self.read(path) != expected:
            raise RuntimeError('CAS conflict')
        self.serial += 1
        self.files[path] = m.Entry(data, str(self.serial), 0, 0,
                                   0o644 if path == m.GUARD else 0o600)
        event = 'guard-write' if path == m.GUARD else json.loads(data)['stage']
        self.events.append(event)
        if self.fail_after == event:
            raise RuntimeError('PRIVATE adapter error')

    def delete(self, path, expected):
        assert path == m.GUARD
        if self.before_delete:
            self.before_delete(path)
        if self.read(path) != expected:
            raise RuntimeError('CAS conflict')
        del self.files[path]
        self.events.append('guard-delete')
        if self.fail_after == 'guard-delete':
            raise RuntimeError('PRIVATE adapter error')


class Timers:
    def __init__(self, events, pins):
        self.events = events
        self.states = tuple(m.TimerState(name, pin, i % 2 == 0, True)
                            for i, (name, pin) in enumerate(pins.timer_sha256))
        self.whatsapp_off = self.worker_off = True
        self.lie = False
        self.fail_after = None

    def snapshot(self):
        return m.TimerSnapshot(self.states, self.whatsapp_off, self.worker_off)

    def verify(self, expected):
        return self.snapshot()  # Library must reject drift, not trust a boolean.

    def change(self, expected, active, operation):
        i = m.TIMERS.index(expected.name)
        assert self.states[i] == expected, 'timer CAS'
        self.events.append(operation + ':' + expected.name)
        if not self.lie:
            states = list(self.states)
            states[i] = replace(expected, active=active, idle=True)
            self.states = tuple(states)
        if self.fail_after == operation:
            raise RuntimeError('PRIVATE timer error')

    def quiesce(self, expected):
        self.change(expected, False, 'stop')

    def resume(self, expected):
        self.change(expected, True, 'start')


class External:
    def __init__(self):
        self.lock = self.policies = self.writers = True
        self.authorized = False
        self.raw = False
        self.check_hook = None

    def check(self, owner, pins):
        if self.check_hook:
            self.check_hook()
        if self.raw:
            return True
        return m.FenceEvidence(owner, pins, self.lock, self.policies, self.writers)

    def authorize_release(self, proof):
        return m.ReleaseAuthorization(proof) if self.authorized else True


class Harness:
    def __init__(self):
        self.events = []
        self.pins = m.Pins('offline-lock-id', '1' * 64, '2' * 64,
                           tuple((name, '3' * 64) for name in m.TIMERS))
        self.owner = 'a' * 32
        self.store, self.external = Store(self.events), External()
        self.timers = Timers(self.events, self.pins)
        self.original = self.timers.states
        self.probe_hook = None
        self.requests = []
        self.fence = self.new()

    def probe(self, request):
        self.requests.append(request)
        proof = m.ProbeProof(request, tuple(m.Denial(e, 418, request.owner, False)
                                           for e in ('http', 'https')))
        return self.probe_hook(proof) if self.probe_hook else proof

    def new(self, owner=None, pins=None):
        return m.Fence(self.store, self.timers, self.external, self.probe,
                       pins or self.pins, owner or self.owner)

    def success(self):
        return m.SuccessProof(self.fence.verify(), 'offline-completion')

    def stage(self):
        return json.loads(self.store.files[m.JOURNAL].data)['stage']


class MaintenanceFenceTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_deny_only_exact_isolated_guard(self):
        h = self.h
        h.fence.arm()
        doc = json.loads(h.store.files[m.GUARD].data)
        self.assertEqual(set(h.store.files), {m.GUARD, m.JOURNAL})
        self.assertEqual(set(doc), {'http'})
        self.assertEqual(set(doc['http']), {'routers', 'middlewares'})
        middleware, = doc['http']['middlewares'].values()
        self.assertEqual(middleware, {'headers': {'customResponseHeaders': {m.HEADER: h.owner}}})
        routers = doc['http']['routers']
        self.assertEqual(len(routers), 2)
        for entry in ('http', 'https'):
            row = routers['kan140-api-maintenance-' + entry]
            self.assertEqual(row['entryPoints'], [entry])
            self.assertEqual(row['priority'], 1000000)
            self.assertEqual(row['rule'], 'Host(`painel.clicaepede.com.br`) && PathPrefix(`/api`)')
            self.assertEqual(row['service'], 'noop@internal')
            self.assertEqual(row.get('tls'), {} if entry == 'https' else None)
        self.assertEqual(h.stage(), 'armed')
        record = json.loads(h.store.files[m.JOURNAL].data)
        self.assertEqual(record['schema'], 1)
        self.assertNotIn('preparation', record)

    def test_journal_intents_precede_every_mutation(self):
        h = self.h
        h.fence.arm()
        h.external.authorized = True
        h.fence.release(h.success())
        self.assertLess(h.events.index('guard-write-intent'), h.events.index('guard-write'))
        for state in h.original:
            self.assertLess(h.events.index('quiesce-intent:' + state.name),
                            h.events.index('stop:' + state.name))
            if state.active:
                self.assertLess(h.events.index('resume-intent:' + state.name),
                                h.events.index('start:' + state.name))
        self.assertLess(h.events.index('guard-delete-intent'), h.events.index('guard-delete'))
        self.assertEqual(h.stage(), 'released')
        self.assertNotIn(m.GUARD, h.store.files)
        self.assertEqual(h.timers.states, h.original)
        self.assertEqual([e for e in h.events if e.startswith('start:')],
                         ['start:' + s.name for s in h.original if s.active])
        self.assertTrue(all('whatsapp' not in e and 'worker' not in e for e in h.events))

    def test_missing_attribution_even_plain_deny_is_rejected(self):
        for bad in (True, None, 418):
            h = Harness()
            h.probe_hook = lambda p, bad=bad: bad
            with self.assertRaisesRegex(m.Rejected, 'attributed-denial-required'):
                h.fence.arm()
            self.assertEqual(h.stage(), 'guard-written')
            self.assertFalse(any(e.startswith('stop:') for e in h.events))

    def test_wrong_nonce_status_redirect_or_missing_https_rejected(self):
        bad_responses = [
            (m.Denial('http', 418, 'foreign', False), m.Denial('https', 418, 'a' * 32, False)),
            (m.Denial('http', 403, 'a' * 32, False), m.Denial('https', 418, 'a' * 32, False)),
            (m.Denial('http', 418, 'a' * 32, True), m.Denial('https', 418, 'a' * 32, False)),
            (m.Denial('http', 418, 'a' * 32, False),),
        ]
        for responses in bad_responses:
            with self.subTest(responses=responses):
                h = Harness()
                h.probe_hook = lambda p: replace(p, responses=responses)
                with self.assertRaises(m.Rejected):
                    h.fence.arm()
                self.assertIn(m.GUARD, h.store.files)

    def test_probe_replay_rejected_and_challenges_are_fresh(self):
        h = self.h
        h.fence.arm()
        stale = h.probe(h.requests[-1])
        h.probe_hook = lambda p: stale
        with self.assertRaisesRegex(m.Rejected, 'attributed-denial-required'):
            h.fence.verify()
        self.assertNotEqual(h.requests[-1].challenge, stale.request.challenge)

    def test_unknown_or_foreign_guard_never_overwritten(self):
        for data in (b'unknown yaml', m.guard_bytes('b' * 32), m.guard_bytes('a' * 32)):
            h = Harness()
            h.store.files[m.GUARD] = m.Entry(data, 'foreign', 0, 0, 0o644)
            before = dict(h.store.files)
            with self.assertRaisesRegex(m.Rejected, 'existing-guard'):
                h.fence.arm()
            self.assertEqual(h.store.files, before)
            self.assertEqual(h.events, [])

    def test_unknown_journal_never_adopted(self):
        h = self.h
        h.store.files[m.JOURNAL] = m.Entry(b'unknown', 'foreign', 0, 0, 0o600)
        with self.assertRaisesRegex(m.Rejected, 'existing-transaction'):
            h.fence.arm()
        self.assertEqual(h.events, [])

    def test_guard_bytes_metadata_and_revision_drift_block_release(self):
        for changes in ({'data': b'{}'}, {'uid': 10}, {'mode': 0o666}, {'revision': 'ABA'}):
            with self.subTest(changes=changes):
                h = Harness()
                h.fence.arm()
                proof = h.success()
                h.external.authorized = True
                h.store.files[m.GUARD] = replace(h.store.files[m.GUARD], **changes)
                before = list(h.events)
                with self.assertRaises(m.Rejected):
                    h.fence.release(proof)
                self.assertEqual(h.events, before)
                self.assertIn(m.GUARD, h.store.files)

    def test_ambiguous_guard_write_pins_intent_and_never_retries(self):
        h = self.h
        h.store.fail_after = 'guard-write'
        with self.assertRaisesRegex(m.Rejected, '^adapter-failed-manual-reconcile$'):
            h.fence.arm()
        self.assertIn(m.GUARD, h.store.files)
        self.assertEqual(h.stage(), 'guard-write-intent')
        events = list(h.events)
        for fence in (h.fence, h.new()):
            with self.assertRaises(m.Rejected):
                fence.arm()
            with self.assertRaises(m.Rejected):
                fence.release(m.SuccessProof(m.Verification(h.owner, '0' * 64, 'x', '2' * 64), 'x'))
        self.assertEqual(h.events, events)

    def test_ambiguous_journal_write_blocks_guard_mutation(self):
        h = self.h
        h.store.fail_after = 'guard-write-intent'
        with self.assertRaises(m.Rejected):
            h.fence.arm()
        self.assertNotIn(m.GUARD, h.store.files)
        with self.assertRaises(m.Rejected):
            h.new().arm()

    def test_each_interrupted_arm_intent_blocks_replay(self):
        stages = ['guard-written', 'armed']
        stages += [prefix + name for name in m.TIMERS
                   for prefix in ('quiesce-intent:', 'quiesced:')]
        for stage in stages:
            with self.subTest(stage=stage):
                h = Harness()
                h.store.fail_after = stage
                with self.assertRaises(m.Rejected):
                    h.fence.arm()
                before = list(h.events)
                with self.assertRaises(m.Rejected):
                    h.new().arm()
                self.assertEqual(before, h.events)

    def test_ambiguous_timer_change_requires_manual_reconcile(self):
        h = self.h
        h.timers.fail_after = 'stop'
        with self.assertRaises(m.Rejected):
            h.fence.arm()
        self.assertEqual(h.stage(), 'quiesce-intent:' + m.TIMERS[0])
        with self.assertRaises(m.Rejected):
            h.new().verify()
        self.assertIn(m.GUARD, h.store.files)

    def test_timer_mismatch_not_accepted_from_successful_return(self):
        h = self.h
        h.timers.lie = True
        with self.assertRaisesRegex(m.Rejected, 'timer-state-mismatch'):
            h.fence.arm()
        self.assertTrue(h.stage().startswith('quiesce-intent:'))

    def test_running_jobs_are_drained_and_verified_idle(self):
        h = self.h
        h.timers.states = tuple(replace(s, idle=False) for s in h.original)
        h.fence.arm()
        self.assertTrue(all(s.idle and not s.active for s in h.timers.states))

    def test_whatsapp_and_worker_must_already_be_off(self):
        for field in ('whatsapp_off', 'worker_off'):
            h = Harness()
            setattr(h.timers, field, False)
            with self.assertRaisesRegex(m.Rejected, 'worker-must-already-be-off'):
                h.fence.arm()
            self.assertEqual(h.events, [])

    def test_worker_or_timer_drift_after_arm_blocks_release(self):
        for field in ('whatsapp_off', 'worker_off', 'timer'):
            h = Harness()
            h.fence.arm()
            proof = h.success()
            h.external.authorized = True
            if field == 'timer':
                h.timers.states = (replace(h.timers.states[0], active=True),) + h.timers.states[1:]
            else:
                setattr(h.timers, field, False)
            before = list(h.events)
            with self.assertRaises(m.Rejected):
                h.fence.release(proof)
            self.assertEqual(before, h.events)

    def test_timer_inventory_and_config_pin_mismatch_rejected(self):
        for change in ('missing', 'extra', 'pin', 'bool'):
            h = Harness()
            if change == 'missing':
                h.timers.states = h.timers.states[:-1]
            elif change == 'extra':
                h.timers.states += (m.TimerState('other.timer', '3' * 64, True, True),)
            elif change == 'pin':
                h.timers.states = (replace(h.timers.states[0], pin='4' * 64),) + h.timers.states[1:]
            else:
                h.timers.states = (replace(h.timers.states[0], active=1),) + h.timers.states[1:]
            with self.assertRaises(m.Rejected):
                h.fence.arm()
            self.assertEqual(h.events, [])

    def test_lock_policy_and_writer_fencing_are_each_required_not_truthy(self):
        for field in ('lock', 'policies', 'writers'):
            for value in (False, 1, 'yes'):
                h = Harness()
                setattr(h.external, field, value)
                with self.assertRaisesRegex(m.Rejected, 'external-fence-required'):
                    h.fence.arm()
                self.assertEqual(h.events, [])
        h = Harness()
        h.external.raw = True
        with self.assertRaisesRegex(m.Rejected, 'external-fence-required'):
            h.fence.arm()

    def test_fence_loss_after_guard_write_stops_before_timer_changes(self):
        h = self.h
        h.external.check_hook = lambda: setattr(h.external, 'writers', m.GUARD not in h.store.files)
        with self.assertRaisesRegex(m.Rejected, 'external-fence-required'):
            h.fence.arm()
        self.assertIn(m.GUARD, h.store.files)
        self.assertEqual(h.stage(), 'guard-write-intent')
        self.assertFalse(any(e.startswith('stop:') for e in h.events))

    def test_guard_cas_collision_preserves_foreign_file(self):
        h = self.h
        foreign = m.Entry(b'foreign', 'foreign', 0, 0, 0o644)
        def race(path):
            if path == m.GUARD:
                h.store.files[path] = foreign
        h.store.before_write = race
        with self.assertRaises(m.Rejected):
            h.fence.arm()
        self.assertEqual(h.store.files[m.GUARD], foreign)
        self.assertEqual(h.stage(), 'guard-write-intent')

    def test_probe_time_guard_drift_detected_before_further_mutation(self):
        h = self.h
        def drift(proof):
            h.store.files[m.GUARD] = replace(h.store.files[m.GUARD], data=b'{}')
            return proof
        h.probe_hook = drift
        with self.assertRaisesRegex(m.Rejected, 'resource-drift'):
            h.fence.arm()
        self.assertFalse(any(e.startswith('stop:') for e in h.events))

    def test_release_blocked_until_explicit_independent_authorization(self):
        h = self.h
        h.fence.arm()
        proof = h.success()
        for invalid in (True, None, replace(proof, completion_id=''),
                        replace(proof, verification=replace(proof.verification, owner='b' * 32))):
            with self.assertRaisesRegex(m.Rejected, 'success-proof-required'):
                h.fence.release(invalid)
        before = list(h.events)
        with self.assertRaisesRegex(m.Rejected, 'release-not-authorized'):
            h.fence.release(proof)
        self.assertEqual(before, h.events)
        h.external.authorized = True
        h.fence.release(proof)
        self.assertEqual(h.stage(), 'released')
        with self.assertRaises(m.Rejected):
            h.new().arm()

    def test_new_instance_verify_and_wrong_owner_or_policy_rejected(self):
        h = self.h
        h.fence.arm()
        self.assertEqual(h.new().verify(), h.fence.verify())
        for fence in (h.new(owner='b' * 32),
                      h.new(pins=replace(h.pins, policy_sha256='4' * 64))):
            with self.assertRaises(m.Rejected):
                fence.verify()

    def test_stale_journal_revision_in_success_proof_rejected(self):
        h = self.h
        h.fence.arm()
        proof = h.success()
        h.external.authorized = True
        entry = h.store.files[m.JOURNAL]
        h.store.files[m.JOURNAL] = replace(entry, revision='new')
        with self.assertRaisesRegex(m.Rejected, 'success-proof-required'):
            h.fence.release(proof)

    def test_interrupted_release_never_replayed_or_auto_rolled_back(self):
        for stage in ('resume-intent:' + m.TIMERS[0], 'resumed:' + m.TIMERS[0],
                      'guard-delete-intent', 'guard-delete', 'released'):
            with self.subTest(stage=stage):
                h = Harness()
                h.fence.arm()
                proof = h.success()
                h.external.authorized = True
                h.store.fail_after = stage
                with self.assertRaises(m.Rejected):
                    h.fence.release(proof)
                before = list(h.events)
                with self.assertRaises(m.Rejected):
                    h.new().release(proof)
                self.assertEqual(before, h.events)

    def test_ambiguous_resume_leaves_guard_and_intent(self):
        h = self.h
        h.fence.arm()
        h.external.authorized = True
        h.timers.fail_after = 'start'
        with self.assertRaises(m.Rejected):
            h.fence.release(h.success())
        self.assertEqual(h.stage(), 'resume-intent:' + m.TIMERS[0])
        self.assertIn(m.GUARD, h.store.files)
        with self.assertRaises(m.Rejected):
            h.new().verify()

    def test_release_guard_delete_cas_collision_preserves_replacement(self):
        h = self.h
        h.fence.arm()
        h.external.authorized = True
        replacement = m.Entry(b'foreign-replacement', 'foreign', 0, 0, 0o644)
        h.store.before_delete = lambda path: h.store.files.update({path: replacement})
        with self.assertRaises(m.Rejected):
            h.fence.release(h.success())
        self.assertEqual(h.store.files[m.GUARD], replacement)
        self.assertEqual(h.stage(), 'guard-delete-intent')
        self.assertNotIn('guard-delete', h.events)

    def test_fence_loss_during_release_keeps_guard(self):
        h = self.h
        h.fence.arm()
        proof = h.success()
        h.external.authorized = True
        def lose_fence(path):
            if path == m.JOURNAL and any(e.startswith('start:') for e in h.events):
                h.external.writers = False
        h.store.before_write = lose_fence
        with self.assertRaisesRegex(m.Rejected, 'external-fence-required'):
            h.fence.release(proof)
        self.assertIn(m.GUARD, h.store.files)
        self.assertNotIn('guard-delete', h.events)

    def test_timer_verify_boolean_not_accepted(self):
        h = self.h
        h.timers.verify = lambda expected: True
        with self.assertRaises(m.Rejected):
            h.fence.arm()
        self.assertIn(m.GUARD, h.store.files)
        self.assertFalse(any(e.startswith('stop:') for e in h.events))

    def test_store_revision_must_advance_after_successful_write(self):
        h = self.h
        write = h.store.write
        def reuse_revision(path, expected, data):
            write(path, expected, data)
            if expected is not None:
                h.store.files[path] = replace(h.store.files[path], revision=expected.revision)
        h.store.write = reuse_revision
        with self.assertRaisesRegex(m.Rejected, 'write-not-confirmed'):
            h.fence.arm()
        self.assertIn(m.GUARD, h.store.files)
        self.assertFalse(any(e.startswith('stop:') for e in h.events))


class PreparedFenceTest(unittest.TestCase):
    def setUp(self):
        import operational_preparation as preparation
        self.preparation = preparation
        self.h = Harness()
        h = self.h
        self.proof = preparation.Prepared(
            owner=h.owner, pins=h.pins, boot_id='11111111-2222-3333-4444-555555555555',
            original=tuple(preparation.OriginalTimer(s.name, s.pin, s.active)
                           for s in h.original),
            host_original=(('cron.service', 'active', 'running'),
                           ('apt-daily.timer', 'inactive', 'dead'),
                           ('apt-daily-upgrade.timer', 'active', 'waiting')),
            journal_revision='prep-rev-1', journal_sha256='4' * 64)
        h.timers.states = tuple(replace(s, active=False, idle=True) for s in h.original)
        self.validations = []

    def validate(self, proof):
        self.validations.append(proof)
        self.assertEqual(proof, self.proof)
        return proof

    def arm(self):
        return self.h.fence.arm_prepared(self.proof, self.validate)

    def rewrite_record(self, change):
        entry = self.h.store.files[m.JOURNAL]
        record = json.loads(entry.data)
        change(record)
        self.h.store.files[m.JOURNAL] = replace(entry, data=m.encode(record))

    def test_schema2_happy_original_flags_no_quiesce_and_no_baseline_rebase(self):
        h = self.h
        stopped = h.timers.states
        # Model the all-off baseline captured by a real TimerControl at PREP.
        h.timers.original = stopped
        result = self.arm()
        record = json.loads(h.store.files[m.JOURNAL].data)
        self.assertIsInstance(result, m.Verification)
        self.assertEqual(record['schema'], 2)
        self.assertEqual(record['preparation'], self.preparation.reference(self.proof))
        self.assertEqual(record['before'], [s.active for s in self.proof.original])
        self.assertEqual(h.timers.original, stopped)
        self.assertEqual(h.timers.states, stopped)
        self.assertEqual(h.events, ['guard-write-intent', 'guard-write', 'guard-written', 'armed'])
        self.assertIs(h.fence.preparation, self.proof)
        self.assertEqual(h.fence.preparation_validator, self.validate)
        self.assertFalse(any(hasattr(s, 'idle') for s in self.proof.original))

    def test_record_load_and_verify_each_freshly_authenticate(self):
        h = self.h
        self.arm()
        calls = len(self.validations)
        before = tuple(m.TimerState(s.name, s.pin, s.active, True) for s in self.proof.original)
        h.fence._record('armed', before, h.store.files[m.GUARD])
        self.assertGreater(len(self.validations), calls)
        calls = len(self.validations)
        h.fence._load()
        self.assertGreater(len(self.validations), calls)
        calls = len(self.validations)
        h.fence.verify()
        self.assertGreater(len(self.validations), calls)
        h.fence.preparation_validator = lambda proof: True
        with self.assertRaisesRegex(m.Rejected, 'authenticated-preparation-required'):
            h.fence.verify()

    def test_real_systemd_adapter_keeps_observed_all_off_original(self):
        from maintenance_timers_test import Host
        host = Host()
        for name in m.TIMERS:
            host.set_active(name, False)
        h = self.h
        h.pins = replace(h.pins, timer_sha256=host.approved)
        self.proof = replace(self.proof, pins=h.pins, original=tuple(
            self.preparation.OriginalTimer(name, pin, i % 2 == 0)
            for i, (name, pin) in enumerate(host.approved)))
        h.timers = host.adapter
        h.fence = h.new()
        self.assertIsNone(h.timers.original)
        self.arm()
        self.assertTrue(all(not s.active and s.idle for s in h.timers.original))
        self.assertEqual(h.timers.current, h.timers.original)
        self.assertEqual(host.commands, [])
        self.assertEqual(json.loads(h.store.files[m.JOURNAL].data)['before'],
                         [s.active for s in self.proof.original])

    def test_missing_boolean_or_different_authenticated_proof_rejected(self):
        for validator in (None, lambda proof: True,
                          lambda proof: replace(proof, journal_revision='other')):
            with self.subTest(validator=validator):
                h = Harness()
                with self.assertRaises(m.Rejected):
                    h.fence.arm_prepared(self.proof, validator)
                self.assertEqual(h.events, [])
                calls = []
                h.external.check = lambda *args: calls.append('external')
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile-required'):
                    h.fence.arm_prepared(self.proof, lambda p: calls.append('validator'))
                self.assertEqual(calls, [])

    def test_invalid_proof_scope_and_shape_rejected_without_mutation(self):
        original = self.proof.original
        bad = [True, replace(self.proof, owner='b' * 32),
               replace(self.proof, pins=replace(self.h.pins, writer_scope_sha256='5' * 64)),
               replace(self.proof, original=original[:-1]),
               replace(self.proof, original=tuple(reversed(original))),
               replace(self.proof, original=(replace(original[0], pin='5' * 64),) + original[1:]),
               replace(self.proof, original=(replace(original[0], active=1),) + original[1:]),
               replace(self.proof, boot_id=''), replace(self.proof, journal_revision=''),
               replace(self.proof, journal_sha256='not-a-sha'),
               replace(self.proof, host_original=self.proof.host_original[:-1]),
               replace(self.proof, host_original=(('cron.service', True, True),)
                       + self.proof.host_original[1:])]
        for proof in bad:
            with self.subTest(proof=proof):
                h = Harness()
                with self.assertRaises(m.Rejected):
                    h.fence.arm_prepared(proof, lambda p: p)
                self.assertEqual(h.events, [])

    def test_current_real_snapshot_must_be_all_off_idle(self):
        for changes in ({'active': True}, {'idle': False}):
            with self.subTest(changes=changes):
                h = Harness()
                h.timers.states = (replace(self.h.timers.states[0], **changes),) + self.h.timers.states[1:]
                with self.assertRaisesRegex(m.Rejected, 'prepared-timers-must-be-quiet'):
                    h.fence.arm_prepared(self.proof, self.validate)
                self.assertEqual(h.events, [])

    def test_reference_tamper_original_tamper_and_schema_downgrade_rejected(self):
        changes = [lambda r: r.update(schema=1),
                   lambda r: r.pop('preparation'),
                   lambda r: r['preparation'].update(journal_revision='tampered'),
                   lambda r: r['preparation'].update(journal_sha256='5' * 64),
                   lambda r: r['before'].__setitem__(0, not r['before'][0])]
        for change in changes:
            with self.subTest(change=change):
                self.setUp()
                self.arm()
                self.rewrite_record(change)
                events = list(self.h.events)
                with self.assertRaises(m.Rejected):
                    self.h.fence.verify()
                self.assertEqual(self.h.events, events)

    def test_preparation_replacement_after_arm_rejected(self):
        self.arm()
        self.h.fence.preparation = replace(self.proof, journal_revision='new')
        self.h.fence.preparation_validator = lambda proof: proof
        with self.assertRaisesRegex(m.Rejected, 'preparation-reference-drift'):
            self.h.fence.verify()

    def test_lost_durable_authentication_and_probe_time_drift_block_verify(self):
        self.arm()
        h = self.h
        events = list(h.events)
        def lost(proof):
            raise RuntimeError('PRIVATE durable PREP changed')
        h.fence.preparation_validator = lost
        with self.assertRaisesRegex(m.Rejected, '^adapter-failed-manual-reconcile$'):
            h.fence.verify()
        self.assertEqual(h.events, events)

        self.setUp()
        self.arm()
        h = self.h
        h.probe_hook = lambda proof: (setattr(h.fence, 'preparation_validator', lost) or proof)
        with self.assertRaisesRegex(m.Rejected, '^adapter-failed-manual-reconcile$'):
            h.fence.verify()

    def test_current_timer_drift_after_arm_rejected_without_mutation(self):
        self.arm()
        h = self.h
        h.timers.states = (replace(h.timers.states[0], active=True),) + h.timers.states[1:]
        events = list(h.events)
        with self.assertRaisesRegex(m.Rejected, 'timer-state-mismatch'):
            h.fence.verify()
        self.assertEqual(h.events, events)

    def test_new_instance_cannot_adopt_schema2_or_rearm(self):
        self.arm()
        events = list(self.h.events)
        with self.assertRaises(m.Rejected):
            self.h.new().verify()
        with self.assertRaises(m.Rejected):
            self.h.new().arm_prepared(self.proof, self.validate)
        self.assertEqual(self.h.events, events)

    def test_legacy_release_rejected_before_authorization_or_timer_calls(self):
        self.arm()
        h = self.h
        h.external.authorized = True
        def forbidden(*args):
            self.fail('legacy release adapter called')
        h.external.authorize_release = h.timers.resume = forbidden
        events = list(h.events)
        with self.assertRaisesRegex(m.Rejected, 'prepared-two-phase-release-required'):
            h.fence.release(h.success())
        self.assertEqual(h.events, events)

    def test_failed_prepared_arm_is_one_shot_without_further_adapter_calls(self):
        for stage in ('guard-write-intent', 'guard-write', 'guard-written', 'armed'):
            with self.subTest(stage=stage):
                self.setUp()
                h = self.h
                h.store.fail_after = stage
                with self.assertRaises(m.Rejected):
                    self.arm()
                events, calls = list(h.events), len(self.validations)
                def forbidden(*args):
                    self.fail('adapter called after failure')
                h.external.check = h.store.read = h.timers.snapshot = forbidden
                for operation in (self.arm, h.fence.arm, h.fence.verify):
                    with self.assertRaises(m.Rejected):
                        operation()
                self.assertEqual(h.events, events)
                self.assertEqual(len(self.validations), calls)


if __name__ == '__main__':
    unittest.main()
