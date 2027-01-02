"""One planned roundtrip while the caller owns the maintenance lock.

This is not the no-data-cut maintenance exercise. A returned Swarm owns
generation 3 with fresh volumes, not the original immutable generation.
"""
import math
import threading
import time

import maintenance_fence as m
import managed_lifecycle as lifecycle
import native_routing as routes
from operational_host import SharedLock

STEPS = ('cutover-intent', 'compose-verified', 'return-intent',
         'return-published', 'return-verified')
RECORD = 'roundtrip.json'


class Supervisor:
    def __init__(self, operator, *, lock, owner, policy_sha256, route_sha256,
                 deadline, verify_public_return, instance_ids_sha256=None):
        self.op = operator
        self.c, self.r = operator.coordinator, operator.routing
        m.require(type(lock) is SharedLock and lock.backup is self.c.backup
                  and lock.runtime is self.c.runtime and lock.held() is True
                  and lock.acquisition_id > 0, 'roundtrip-lock-required')
        m.require(m.hex_pin(owner, 32) and m.hex_pin(policy_sha256) and m.hex_pin(route_sha256)
                  and type(deadline) in (int, float) and math.isfinite(deadline)
                  and callable(verify_public_return), 'roundtrip-input')
        self.lock, self.acquisition = lock, lock.acquisition_id
        self.thread, self.deadline = threading.current_thread(), deadline
        self.owner, self.policy, self.route = owner, policy_sha256, route_sha256
        m.require(instance_ids_sha256 is None or m.hex_pin(instance_ids_sha256), 'instance-pin')
        self.instance_ids_sha256 = instance_ids_sha256
        self.public = verify_public_return
        self.previous = None
        self.used = False

    def _boundary(self):
        m.require(threading.current_thread() is self.thread and time.monotonic() < self.deadline
                  and self.lock.held() is True and self.lock.acquisition_id == self.acquisition
                  and self.r.fence() is True and self.c.gates() == lifecycle.REQUIRED_GATES,
                  'roundtrip-boundary')

    def _unchanged(self):
        self._boundary()
        if self.previous is None:
            m.require(not self.c.files.exists(RECORD), 'roundtrip-existing')
        else:
            m.require(lifecycle.same(self.c.files.read(RECORD), self.previous), 'roundtrip-drift')

    def _route_state(self, returned):
        row, version = self.r._load()
        m.require(row['schema'] == 2 and row['before_sha256'] == self.route
                  and routes.digest(row['before_route'].encode()) == self.route
                  and row['native_verified'] and row['cut_verified']
                  and row['external_verified'] is not returned
                  and all(row[k] is returned for k in
                          ('rollback_intent', 'delete_intent', 'delete_verified', 'restored')),
                  'roundtrip-route-stage')
        current = routes.decode(self.r.store.read_route())
        routers = routes.validate_route(current, self.r.protected, legacy=returned)
        if returned:
            m.require(self.r._domains() is None and
                      lifecycle.same(current, routes.decode(row['before_route'].encode())),
                      'roundtrip-route-not-restored')
        else:
            m.require(not any(k in routers for k in routes.SELECTORS)
                      and self.r._domains() == self.r.domain, 'roundtrip-native-route')
        return version

    def _observe(self, returned):
        c = self.c
        c.idle()
        c.validate_stage()
        state = c.files.read('lifecycle.json')
        m.require(lifecycle.same(state, c.state) and c.native().get('enabled') is not returned,
                  'roundtrip-controller-drift')
        owner = c.runtime.load()
        m.require(lifecycle.same(owner, c.files.read('ownership.json'))
                  and lifecycle.same(c.files.read('managed'),
                                     dict(schema=1, generation=3 if returned else 2)),
                  'roundtrip-owner-drift')
        if returned:
            m.require(state['phase'] == 'swarm-active-route-gated'
                      and state['rollback_started'] is True, 'roundtrip-return-phase')
            records = state['rollback_services']
            source, receipt, expected = c.rollback_documents(records)
            m.require(lifecycle.same(owner, expected)
                      and lifecycle.same(c.files.read('swarm.json'), source)
                      and lifecycle.same(c.files.read('compose-disabled.json'), receipt),
                      'roundtrip-return-publication')
            c.quiescent(set(c.runtime.VOLUMES.values()) | set(lifecycle.managed.OLD_VOLUMES.values()))
            c.verify_rollback_freshness()
            c.verify_rollback_targets()
            m.require(c.rollback_healthy(records, check_quiet=True) is True, 'roundtrip-health')
        else:
            m.require(state['phase'] == 'compose-active-route-gated'
                      and owner['runtime'] == 'compose' and owner['generation'] == 2
                      and c.swarm_zero() and c.verify_compose(check_quiet=True) is True,
                      'roundtrip-compose')
        writers = {}
        if returned:
            inventory = c.engine.inventory()
            for role, record in records.items():
                rows = [item for item in inventory if item['State']['Running']
                        and not item['State']['Restarting']
                        and item['Config']['Labels'].get('com.docker.swarm.service.id') == record['service_id']]
                m.require(len(rows) == 1 and m.hex_pin(rows[0]['Id']), 'roundtrip-writer-count')
                item = rows[0]
                writers[role] = dict(id=item['Id'], pin=lifecycle.container_pin(item),
                                     started=item['State'].get('StartedAt'), restarts=item.get('RestartCount'))
        return dict(writers=writers, route_journal=self._route_state(returned), lifecycle=lifecycle.digest(state),
                    ownership=lifecycle.digest(owner))

    def _checkpoint(self, stage):
        self._unchanged()
        history = self.previous['history'] if self.previous else []
        m.require(len(history) < len(STEPS) and stage == STEPS[len(history)], 'roundtrip-order')
        evidence = {}
        if stage == STEPS[0]:
            m.require(self.r.store.read_record() is None and self.c.runtime.load() is None
                      and not any(self.c.files.exists(n) for n in ('managed','ownership.json','lifecycle.json'))
                      and routes.digest(self.r.store.read_route()) == self.route, 'roundtrip-not-pristine')
        else:
            evidence = self._observe(stage in STEPS[3:])
            if stage in (STEPS[2], STEPS[4]):
                m.require(lifecycle.same(history[-1]['evidence'], evidence), 'roundtrip-proof-drift')
        record = dict(schema=1, owner=self.owner, policy=self.policy, route=self.route,
                      history=history + [dict(stage=stage, evidence=evidence)])
        self._unchanged()
        self.c.files.write(RECORD, record)
        self.previous = record
        self._unchanged()
        return True

    def _verify_public(self):
        self._unchanged()
        entry = self.previous['history'][-1]
        m.require(entry['stage'] == 'return-published', 'roundtrip-public-order')
        cid = entry['evidence']['writers']['evolution']['id']
        if self.instance_ids_sha256 is not None:
            return self.public(self.instance_ids_sha256, cid)
        return self.public(cid)

    def run(self):
        m.require(not self.used, 'roundtrip-single-use')
        self.used = True
        self._boundary()
        result = self.op.rehearse(self.route, checkpoint=self._checkpoint,
                                  verify_return=self._verify_public, maintenance_lock=self.lock)
        self._unchanged()
        m.require(result['return_verified'] is True and self.previous['history'][-1]['stage'] == STEPS[-1],
                  'roundtrip-incomplete')
        receipt = self._receipt()
        self.verify_completion(receipt)
        return receipt

    def _receipt(self):
        return dict(owner=self.owner, policy=self.policy, receipt=lifecycle.digest(self.previous),
                    generation=3, maintenance_released=False)

    def verify_completion(self, receipt):
        """Re-read the recovered authority under the original lock; never release it."""
        self._unchanged()
        m.require(self.used and self.previous and lifecycle.same(receipt, self._receipt())
                  and tuple(entry['stage'] for entry in self.previous['history']) == STEPS,
                  'roundtrip-receipt-invalid')
        with self.c.maintenance_scope(self.lock):
            evidence = self._observe(True)
            m.require(lifecycle.same(evidence, self.previous['history'][-1]['evidence']),
                      'roundtrip-completion-drift')
        self._unchanged()
        return True
