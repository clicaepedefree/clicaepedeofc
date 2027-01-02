"""Scheduled release after a generation-3 return. No replay or implicit retry."""
from dataclasses import asdict, dataclass
import copy

import maintenance_fence as m
import managed_lifecycle as life
import native_routing as nr
import operational_exclusion as x
from operational_preparation import reference
from roundtrip_supervisor import Supervisor, RECORD


@dataclass(frozen=True)
class Result:
    scope: str
    owner: str
    verification: m.Verification
    completion_id: str
    receipt: dict
    preparation_sha256: str


def valid_record(row, scope, preparation):
    receipt = row.get('receipt')
    return (scope.scope == x.RETURN_SCOPE and row.get('scope') == scope.scope
            and row.get('owner') == scope.owner and type(preparation) is dict
            and preparation.get('owner') == scope.owner
            and row.get('preparation_sha256') == m.sha(m.encode(preparation))
            and type(receipt) is dict and m.hex_pin(receipt.get('receipt'))
            and life.same(receipt, dict(owner=scope.owner, policy=scope.pins.policy_sha256,
                          receipt=receipt['receipt'], generation=3, maintenance_released=False))
            and row.get('completion_id') == 'roundtrip-' + life.digest(receipt))


class Completion:
    def __init__(self, scope, lock, prepared, authenticate, factory, evidence_reader,
                 route_reader, boundary):
        m.require(scope.scope == x.RETURN_SCOPE and prepared.pins == scope.pins
                  and prepared.owner == scope.owner and all(callable(fn) for fn in
                  (authenticate, factory, evidence_reader, boundary)), 'return-binding')
        self.scope, self.lock, self.prepared = scope, lock, prepared
        self.authenticate, self.factory = authenticate, factory
        self.read, self.routes, self.boundary = evidence_reader, route_reader, boundary
        self.used = self.returned = False

    def _gate(self):
        m.require(self.boundary() is True and self.authenticate(self.prepared) == self.prepared,
                  'return-preparation-drift')

    def execute(self, verification, manifest):
        m.require(not self.used and self.lock.held() is True and type(verification) is m.Verification
                  and verification.owner == self.scope.owner
                  and verification.writer_scope_sha256 == self.scope.pins.writer_scope_sha256
                  and verification.guard_sha256 == m.sha(m.guard_bytes(self.scope.owner)), 'return-scope')
        self.used = True
        self._gate()
        s = self.supervisor = self.factory()
        m.require(type(s) is Supervisor and s.lock is self.lock and s.owner == self.scope.owner
                  and s.policy == self.scope.pins.policy_sha256 == m.sha(m.encode(manifest))
                  and s.route == manifest['legacy_route_sha256']
                  and s.instance_ids_sha256 == manifest['instance_ids_sha256'], 'return-supervisor')
        receipt = s.run()
        self._gate()
        self.record = Result(self.scope.scope, s.owner, verification,
                             'roundtrip-' + life.digest(receipt), copy.deepcopy(receipt),
                             m.sha(m.encode(reference(self.prepared))))
        m.require(valid_record(asdict(self.record), self.scope, reference(self.prepared)),
                  'return-receipt')
        self.returned = True
        return copy.deepcopy(self.record)

    def __call__(self, proof, pins=None):
        # Scheduler checkpoints can own a later lock acquisition or none. Never
        # re-enter the fence, call a mutation or reuse a stale locked observation.
        self._gate()
        m.require(self.returned and type(proof) is m.SuccessProof
                  and proof.verification == self.record.verification
                  and proof.completion_id == self.record.completion_id
                  and (pins is None or pins == self.scope.host_pins), 'return-proof')
        host = self.read()
        event = host['exercise']
        m.require(life.same(host['pins'], asdict(self.scope.host_pins))
                  and event['stage'] == 'exercise-completed' and event['scope'] == self.scope.scope
                  and event['owner'] == self.scope.owner
                  and life.same(event['completion'], asdict(self.record)), 'return-host-journal')
        s = self.supervisor
        c = s.c
        row = c.files.read(RECORD)
        m.require(life.digest(row) == self.record.receipt['receipt'], 'return-journal-drift')
        evidence = row['history'][-1]['evidence']
        state = c.files.read('lifecycle.json')
        owner = c.runtime.load()
        m.require(life.digest(state) == evidence['lifecycle'] and life.same(state, c.state)
                  and life.digest(owner) == evidence['ownership']
                  and life.same(c.files.read('ownership.json'), owner)
                  and life.same(c.files.read('managed'), dict(schema=1, generation=3)),
                  'return-data-drift')
        records = state['rollback_services']
        source, disabled, expected = c.rollback_documents(records)
        m.require(life.same(owner, expected) and life.same(c.files.read('swarm.json'), source)
                  and life.same(c.files.read('compose-disabled.json'), disabled)
                  and c.native().get('enabled') is False, 'return-controller-drift')
        c.validate_stage()
        c.quiescent(set(c.runtime.VOLUMES.values()) | set(life.managed.OLD_VOLUMES.values()))
        m.require(c.rollback_healthy(records) is True, 'return-health')
        inventory = c.engine.inventory()
        for role, pin in evidence['writers'].items():
            items = [i for i in inventory if i['State']['Running']
                     and i['Config']['Labels'].get('com.docker.swarm.service.id') == records[role]['service_id']]
            m.require(len(items) == 1 and items[0]['Id'] == pin['id']
                      and life.container_pin(items[0]) == pin['pin']
                      and items[0]['State'].get('StartedAt') == pin['started']
                      and items[0].get('RestartCount') == pin['restarts'], 'return-writer-drift')
        m.require(c.quiet_check(evidence['writers']['evolution']['id']) is True, 'return-not-quiet')
        raw = self.routes.read_record()
        m.require(nr.digest(raw) == evidence['route_journal']
                  and nr.digest(self.routes.read_route()) == s.route
                  and not s.r._delta(nr.decode(raw)['domain_baseline'],
                                     s.r._validate_inventory(s.r.read_domains())), 'return-route-drift')
        self._gate()
        return True
