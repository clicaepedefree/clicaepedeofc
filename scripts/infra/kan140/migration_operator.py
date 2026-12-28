"""Bounded composition of injected lifecycle and native routing authorities.

Import-only: no CLI, credentials, network clients, retries or automatic recovery.
The caller supplies actual evidence collectors; offline tests are not production
approval. Coordinator retains all data-authority/partial-copy rejection policy.
Its operation_scope must hold the real backup.lock continuously and be reused by
its internal operations. A missing scope or rollback hook contract fails closed.
"""

import re

from managed_lifecycle import REQUIRED_GATES, Rejected, require, same


ROLLBACK_RESULT = {
    'phase': 'routing-rollback-complete-old-restart-pending',
    'old_restarted': False,
    'data_rollback_proven': False,
}


class MigrationOperator:
    """Join an existing Coordinator and Routing without replacing their gates.

    workload_check, source_freshness and target_continuity must already be bound
    on the Coordinator. The four named proof callbacks are mandatory, fresh
    collectors, not booleans or inferred API acknowledgements. Routing enforces
    literal True from each callback. No public proof is used before route cut.
    Hooks remain installed for explicit recover/reconcile calls on this operator;
    reconstruct recovery with fresh dependencies, not a second wrapper on the
    same Coordinator. The installer still owns exclusive external writer fencing.
    """

    def __init__(self, *, coordinator, routing, before_deploy, native_preproof,
                 public_postproof, managed_quiesced):
        self.coordinator, self.routing = coordinator, routing
        self.before_deploy = before_deploy
        self.native_preproof = native_preproof
        self.public_postproof = public_postproof
        self.managed_quiesced = managed_quiesced
        self._dependencies()
        for name in ('before_deploy', 'before_rollback_resume'):
            require(hasattr(coordinator, name), 'coordinator-hook-unavailable')
            require(getattr(coordinator, name) is None, 'coordinator-hook-preexists')
        # Keep stable identities so later hook replacement is detected pre-effect.
        self._deploy_hook = self._register_native
        self._rollback_hook = self._rollback_routes
        coordinator.before_deploy = self._deploy_hook
        coordinator.before_rollback_resume = self._rollback_hook

    def _dependencies(self):
        c, r = self.coordinator, self.routing
        for name in ('operation_scope', 'cutover', 'contain', 'recover', 'reconcile_partial',
                     'gates', 'workload_check', 'source_freshness'):
            require(callable(getattr(c, name, None)), 'coordinator-dependency-' + name)
        targets = getattr(c, 'target_continuity', None)
        require(all(callable(getattr(targets, name, None)) for name in ('capture', 'verify')),
                'rollback-target-proof-unavailable')
        for name in ('begin', 'registerNative', 'cutLegacy', 'verifyNative',
                     'rollbackRoutes', 'fence', 'read_domains'):
            require(callable(getattr(r, name, None)), 'routing-dependency-' + name)
        for name in ('before_deploy', 'native_preproof', 'public_postproof', 'managed_quiesced'):
            require(callable(getattr(self, name)), 'proof-unavailable-' + name)

    def _ready(self):
        self._dependencies()
        require(self.coordinator.before_deploy is self._deploy_hook and
                self.coordinator.before_rollback_resume is self._rollback_hook,
                'coordinator-hook-replaced')

    def _register_native(self):
        return self.routing.registerNative(self.before_deploy)

    def _rollback_routes(self):
        result = self.routing.rollbackRoutes(self.managed_quiesced)
        require(type(result) is dict and same(result, ROLLBACK_RESULT),
                'routing-rollback-unproven')
        return True

    def cutover(self, expected_route_sha256):
        """One attempt; exceptions preserve journals and never trigger recovery."""
        self._ready()
        require(isinstance(expected_route_sha256, str) and
                re.fullmatch(r'[a-f0-9]{64}', expected_route_sha256), 'route-sha256-required')
        with self.coordinator.operation_scope():
            self._ready()
            require(self.coordinator.gates() == REQUIRED_GATES, 'external-gates-unproven')
            self.routing.begin(expected_route_sha256)
            lifecycle = self.coordinator.cutover()
            try:
                self.routing.cutLegacy(self.native_preproof)
                routing = self.routing.verifyNative(self.public_postproof)
            except BaseException as failure:
                # Coordinator handles its own failures. After publication, stop
                # only validated managed writers under the same backup lock.
                try:
                    self.coordinator.contain()
                except BaseException as containment:
                    # Quiescence is unproven. Never retry or roll back here.
                    raise failure from containment
                raise
            return {'lifecycle': lifecycle, 'routing': routing}

    def recover(self):
        """Explicit data-aware recovery; routing runs at the pre-resume hook."""
        self._ready()
        with self.coordinator.operation_scope():
            self._ready()
            return self.coordinator.recover()

    def reconcile_partial(self):
        """Delegate only; legacy/incomplete-copy states are not made recoverable."""
        self._ready()
        with self.coordinator.operation_scope():
            self._ready()
            return self.coordinator.reconcile_partial()
