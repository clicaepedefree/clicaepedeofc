"""Independent no-data-cut completion checks; no commands run on import.

The caller supplies the reviewed fixed Docker transport and authenticated panel
client. The original managed.baseline implementation authenticates the legacy
stack. This module does not authorize production migration or actor exclusion.
"""
import copy
from dataclasses import asdict
import json
import os
from pathlib import Path

import maintenance_fence as m
import managed_cutover as managed
import panel_client as panel
import panel_preparation as prep
from operational_exercise import ExerciseCompletion, ExerciseScope


COMPOSE_SHA = '330e2732076c0f19eb525a49ea6f34fc47e042af09eb16c055c79ee798498357'
LEGACY_SHA = '7345f5a9ddc189d8e3a27e6c06a0119cf385cf132447ccd0c88a69fbc2f1eade'

SERVICE_IDS = {'postgres': 'k9rn3w98kn0339uxbmxxbyh9r',
               'redis': 'w6b66qimrdsvhhyltp4ajhqub',
               'evolution': 'ub5okuqx5jkxa0d7qca6smhy1'}
SILENT_JS = r"""
const fs=require('node:fs');
(async()=>{
 const headers={apikey:fs.readFileSync('/run/secrets/api_key','utf8').trim()};
 const get=async path=>{const r=await fetch('http://127.0.0.1:8080'+path,
  {headers,redirect:'error',signal:AbortSignal.timeout(5000)});
  if(r.status!==200)throw Error();return r.json()};
 const s=await get('/settings/find/clica-store-9-wa-1');
 const w=await get('/webhook/find/clica-store-9-wa-1');
 const c=await get('/instance/connectionState/clica-store-9-wa-1');
 if(s.rejectCall!==false||s.msgCall!==''||w.enabled!==false||c.instance.state!=='open')throw Error();
 console.log(JSON.stringify({calls_paused:true,webhook_paused:true,provider_state:'open'}));
})().catch(()=>process.exit(1));
"""


def verify_silence(docker, container_id):
    """Read the actual paired QA instance, never update provider settings."""
    result = docker.run('exec', container_id, 'node', '-e', SILENT_JS)
    m.require(type(result.stdout) is bytes and len(result.stdout) <= 4096,
              'completion-silence-response')
    try:
        silent = json.loads(result.stdout)
    except Exception:
        raise m.Rejected('completion-silence-response') from None
    m.require(type(silent) is dict and set(silent) == {'calls_paused', 'webhook_paused', 'provider_state'}
              and silent['calls_paused'] is True and silent['webhook_paused'] is True
              and silent['provider_state'] == 'open', 'completion-bot-not-silent')
    return True


class Completion:
    def __init__(self, docker, runtime, api, trusted_bytes, *, owner, source_sha256, guard_sha256,
                 deadline_check, exists=os.path.lexists):
        m.require(m.hex_pin(owner, 32) and m.hex_pin(source_sha256) and m.hex_pin(guard_sha256), 'completion-input')
        self.docker, self.runtime, self.api = docker, runtime, api
        self.read, self.owner, self.source = trusted_bytes, owner, source_sha256
        self.deadline, self.exists = deadline_check, exists
        self.guard_sha256 = guard_sha256
        self.before = None
        self.evidence_reader = None

    def _fixed(self):
        m.require(self.deadline() is True, 'completion-deadline')
        for name in ('managed', 'ownership.json', 'lifecycle.json'):
            m.require(not self.exists(self.runtime.ROOT / name), 'completion-data-cut-detected')
        for path, pin in ((self.runtime.ROOT / 'compose.json', COMPOSE_SHA),
                          (Path('/etc/easypanel/traefik/config/kan131-qa.yaml'), LEGACY_SHA),
                          (Path('/etc/easypanel/traefik/config/custom.yaml'), self.guard_sha256)):
            m.require(m.sha(self.read(path)) == pin, 'completion-fixed-source-drift')
        spec = prep.service_record(self.api.call('inspectComposeService', panel.service_payload()))
        m.require(spec.get('type') == 'compose' and spec.get('projectName') == panel.PROJECT
                  and spec.get('name') == panel.SERVICE and spec.get('enabled') is False,
                  'completion-fixture-not-disabled')
        source = spec.get('source')
        m.require(type(source) is dict and source.get('type') == 'inline'
                  and type(source.get('content')) is str
                  and m.sha(source['content'].encode('utf8')) == self.source,
                  'completion-fixture-source-drift')
        m.require(prep.actions_terminal(self.api.call('listActions', panel.actions_payload())) is True,
                  'completion-panel-actions-active')

    @staticmethod
    def _identity(records):
        m.require(type(records) is dict and set(records) == set(SERVICE_IDS), 'completion-roles')
        result = {}
        for role, approved in SERVICE_IDS.items():
            record = records[role]
            service = record['service']
            m.require(service['ID'] == approved, 'completion-service-id-drift')
            # Backup may legitimately recreate a task/version after timers resume.
            # The service identity and full specification must not change.
            result[role] = dict(service_id=service['ID'], spec=copy.deepcopy(service['Spec']))
        return result

    def _observe(self):
        self._fixed()
        _, records = managed.baseline(self.docker)
        identity = self._identity(records)
        verify_silence(self.docker, records['evolution']['container_id'])
        self._fixed()
        _, after = managed.baseline(self.docker)
        m.require(self._identity(after) == identity, 'completion-service-read-drift')
        m.require(self.deadline() is True, 'completion-deadline')
        return identity

    def capture(self):
        m.require(self.before is None, 'completion-baseline-single-use')
        before = self._observe()
        self.before = copy.deepcopy(before)
        return dict(schema=1, mode='MAINTENANCE_EXERCISE_NO_DATA_CUT',
                    baseline_sha256=m.sha(m.encode(before)), production_cutover=False)

    def __call__(self, proof, host_pins=None):
        m.require(self.before is not None and type(proof) is m.SuccessProof
                  and type(proof.verification) is m.Verification
                  and proof.verification.owner == self.owner
                  and proof.verification.guard_sha256 == m.sha(m.guard_bytes(self.owner))
                  and proof.completion_id == 'maintenance-exercise-' + self.owner,
                  'completion-proof-scope')
        m.require(callable(self.evidence_reader), 'completion-durable-reference-required')
        evidence = self.evidence_reader()
        event = evidence.get('exercise') if type(evidence) is dict else None
        record = event.get('completion') if type(event) is dict else None
        m.require(type(event) is dict and event.get('stage') == 'exercise-completed'
                  and event.get('owner') == self.owner
                  and event.get('scope') == 'MAINTENANCE_EXERCISE_NO_DATA_CUT'
                  and type(record) is dict
                  and record.get('scope') == 'MAINTENANCE_EXERCISE_NO_DATA_CUT'
                  and record.get('verification') == asdict(proof.verification)
                  and record.get('completion_id') == proof.completion_id
                  and record.get('owner') == self.owner
                  and record.get('no_data_cut') is True
                  and record.get('baseline_sha256') == record.get('final_sha256')
                  == m.sha(m.encode(self.before)), 'completion-durable-reference-invalid')
        if host_pins is not None:
            import operational_host as host
            m.require(type(host_pins) is host.HostPins and type(evidence.get('pins')) is dict
                      and evidence['pins'] == json.loads(m.encode(asdict(host_pins))),
                      'completion-host-pins-mismatch')
        m.require(self._observe() == self.before, 'completion-legacy-spec-changed')
        return True

    def exercise(self, scope, verification):
        m.require(type(scope) is ExerciseScope and scope.owner == self.owner
                  and type(verification) is m.Verification and verification.owner == self.owner
                  and verification.guard_sha256 == m.sha(m.guard_bytes(self.owner))
                  and verification.writer_scope_sha256 == scope.pins.writer_scope_sha256
                  and self.before is not None, 'completion-exercise-scope')
        final = self._observe()
        m.require(final == self.before, 'completion-legacy-spec-changed')
        return ExerciseCompletion(scope.scope, self.owner, verification,
                                  'maintenance-exercise-' + self.owner,
                                  m.sha(m.encode(self.before)), m.sha(m.encode(final)), True)
