"""Bind native QA proofs only inside an independently fenced transaction.

No CLI or automatic actions. The caller owns the verified manifest, exclusion,
stage, transfer, authenticated SSH channel and a supervised outer deadline.
"""
from functools import partial

import managed_lifecycle
import maintenance_fence as m
import migration_operator
import native_routing
import operational_completion
import operational_proofs
import operational_proxy as proxy
import public_exchange
import rollback_freshness


def bind(**kwargs):
    return _build(**kwargs)[0]


def bind_rehearsal(*, lock, policy_sha256, route_sha256, instance_ids_sha256, **kwargs):
    """Caller supplies the pre-cut instance pin and handles two independent challenges."""
    from roundtrip_supervisor import Supervisor
    m.require(m.hex_pin(instance_ids_sha256), 'roundtrip-instance-pin')
    operator, proofs = _build(**kwargs)
    exchange = public_exchange.PublicExchange(kwargs['read_fd'], kwargs['write_fd'],
                                              deadline=kwargs['deadline'])
    return Supervisor(operator, lock=lock, owner=kwargs['owner'], policy_sha256=policy_sha256,
                      route_sha256=route_sha256, deadline=kwargs['deadline'],
                      instance_ids_sha256=instance_ids_sha256,
                      verify_public_return=partial(proofs.public_return, exchange))


def _build(*, api, engine, backup, runtime, docker, fixture, stage, transfer,
         gates, fence, domain_id, owner, admin_address, default_hostname,
         guard_pin, pristine_files, read_fd, write_fd, deadline):
    m.require(m.hex_pin(owner, 32) and callable(fence) and fence() is True,
              'migration-fence-required')
    external = proxy.ExternalCheck(docker, proxy.ProxyFiles(fence), api,
        admin_address=admin_address, default_hostname=default_hostname,
        loaded_config=proxy.DockerLoadedConfig(docker))
    m.require(external.guard_sha256 == guard_pin, 'migration-guard-drift')
    routing = native_routing.Routing(api, native_routing.Files(fence),
        lambda: api.call('listDomains', {}), domain_id=domain_id, fence=fence,
        proxy_cleanup=partial(external.verify_removed, maintenance_owner=owner))
    coordinator = managed_lifecycle.Coordinator(api=api, engine=engine, backup=backup,
        runtime=runtime, stage=stage, transfer=transfer, fixture=fixture, gates=gates,
        quiet_check=partial(operational_completion.verify_silence, docker),
        rollback_freshness=rollback_freshness.RollbackFreshness(docker, runtime),
        rollback_targets=rollback_freshness.RollbackTargets(docker, runtime))
    public = public_exchange.PublicExchange(read_fd, write_fd, deadline=deadline)
    proofs = operational_proofs.LiveProofs(coordinator, routing, docker, engine, runtime,
        api, external, pristine_files, public, create_domain_pin=proxy.BACKEND_SHA256)
    coordinator.workload_check = proofs.workload_check
    def verify_publication():
        for verify in (lambda: external.verify_loaded_native(routing.domain['id'], owner),
                       proofs.public_postproof,
                       lambda: external.verify_loaded_native(routing.domain['id'], owner)):
            m.require(fence() is True and verify() is True, 'migration-publication-unproven')
        return fence() is True

    return migration_operator.MigrationOperator(coordinator=coordinator, routing=routing,
        before_deploy=proofs.before_deploy, native_preproof=proofs.native_preproof,
        public_postproof=verify_publication, managed_quiesced=proofs.managed_quiesced), proofs
