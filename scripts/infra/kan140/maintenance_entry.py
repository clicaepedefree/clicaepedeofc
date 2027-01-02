"""Versioned operator boundary. Caller provides frozen, supervised root bindings.

Default mode only observes. This module has no SSH, credentials, discovery,
installation or replay path. A new window and independently approved source
bundle must precede Execute; code publication alone is not such approval.
"""
from pathlib import Path
import subprocess
from types import ModuleType

import maintenance_fence as m
from operational_schedule import Environment


_ERROR_TYPES = {
    AssertionError: 'AssertionError', AttributeError: 'AttributeError',
    TypeError: 'TypeError', KeyError: 'KeyError', IndexError: 'IndexError',
    ValueError: 'ValueError', FileNotFoundError: 'FileNotFoundError',
    PermissionError: 'PermissionError', BlockingIOError: 'BlockingIOError',
    ProcessLookupError: 'ProcessLookupError', TimeoutError: 'TimeoutError',
    OSError: 'OSError', RuntimeError: 'RuntimeError',
    UnicodeDecodeError: 'UnicodeDecodeError', KeyboardInterrupt: 'KeyboardInterrupt',
    SystemExit: 'SystemExit', subprocess.TimeoutExpired: 'TimeoutExpired',
    m.Rejected: 'Rejected',
}
_ERROR_CODES = frozenset({
    'preparation-adapter-failed-manual-reconcile',
    'systemctl-unknown-outcome', 'systemctl-cleanup-unknown-outcome',
})
_LIBRARY_SOURCES = frozenset(name + '.py' for name in (
    'compose_plan engine_transport maintenance_entry maintenance_fence '
    'maintenance_inventory maintenance_probe maintenance_store maintenance_timers '
    'maintenance_unit_files managed_cutover managed_lifecycle migration_contract '
    'migration_operator native_routing operational_bootstrap operational_completion '
    'operational_exclusion operational_exercise operational_host operational_preparation '
    'operational_preparation_runtime operational_proofs operational_proxy '
    'operational_readers operational_release operational_restore operational_schedule '
    'panel_access panel_client panel_preparation pristine_image rollback_freshness '
    'rollback_plan volume_transfer volume_transfer_native workload_contract'
).split())


def _frames(exc):
    frames = []
    library = Path(__file__).resolve().parent
    tb = BaseException.__getattribute__(exc, '__traceback__')
    while tb is not None:
        path = Path(tb.tb_frame.f_code.co_filename)
        if (path.name in _LIBRARY_SOURCES and path.is_absolute()
                and path.parent.resolve() == library):
            frames.append(dict(file=path.name, line=tb.tb_lineno))
        tb = tb.tb_next
    return frames[-8:]


def _exception_chain(exc, env):
    types = dict(_ERROR_TYPES)
    # The frozen caller authenticates this canonical module before Environment
    # construction. Do not import or discover a backup binding for diagnostics.
    backup = getattr(env, 'backup', None) if type(env) is Environment else None
    if (type(backup) is ModuleType and backup.__dict__.get('__name__') == 'backup'
            and backup.__dict__.get('__file__') == '/opt/clicaepede/kan133/backup.py'):
        busy = backup.__dict__.get('LockBusy')
        if type(busy) is type and issubclass(busy, Exception) and busy.__module__ == 'backup':
            types[busy] = 'LockBusy'
    chain, seen = [], set()
    while exc is not None and len(chain) < 6 and id(exc) not in seen:
        seen.add(id(exc))
        code = 'redacted'
        if type(exc) is m.Rejected:
            args = BaseException.__getattribute__(exc, 'args')
            if len(args) == 1 and type(args[0]) is str and args[0] in _ERROR_CODES:
                code = args[0]
        kind = next((label for candidate, label in types.items() if type(exc) is candidate), 'redacted')
        chain.append(dict(error_type=kind,
                          error_code=code, frames=_frames(exc)))
        cause = BaseException.__getattribute__(exc, '__cause__')
        exc = cause if cause is not None else BaseException.__getattribute__(exc, '__context__')
    return chain


def run_environment(env, *, mode='Preflight', exclusive_window_confirmed=False):
    phase = 'authorization'
    try:
        from operational_exclusion import RETURN_SCOPE
        m.require(type(env) is Environment and mode in ('Preflight', 'Execute', 'Roundtrip'),
                  'entry-scope-required')
        returning = getattr(getattr(env, 'scope', None), 'scope', None) == RETURN_SCOPE
        m.require(mode == 'Preflight' or (mode == 'Roundtrip') == returning, 'entry-mode-mismatch')
        m.require(type(exclusive_window_confirmed) is bool and
                  (mode == 'Preflight' or exclusive_window_confirmed),
                  'entry-exclusive-window-required')
        m.require(env.boundary() is True, 'entry-supervision-required')
        phase = 'preflight' if mode == 'Preflight' else 'preparation'
        result = env.preflight() if mode == 'Preflight' else env.execute()
        m.require(type(result) is dict and result.get('production_cutover') is False
                  and result.get('status') == ('observed' if mode == 'Preflight' else 'pass'),
                  'entry-result-unproven')
        return dict(result, maintenance_attempted=env.maintenance_attempted,
                    manual_reconcile_required=False)
    except BaseException as exc:
        attempted = getattr(env, 'maintenance_attempted', False) is True
        preparation = getattr(env, 'preparation', None)
        reconcile = attempted or getattr(preparation, 'started', False) is True
        current = getattr(env, 'phase', phase) if mode in ('Execute', 'Roundtrip') else phase
        exercise = getattr(env, 'exercise', None)
        if current == 'exercise' and exercise is not None:
            current = exercise.phase
        # No exception messages, locals, argv, API payloads or credentials leave
        # this boundary. Source locations aid diagnosis without revealing values.
        chain = _exception_chain(exc, env)
        return dict(status='unproven', mode=mode if mode in ('Preflight', 'Execute', 'Roundtrip') else 'invalid',
                    phase=current, production_cutover=False,
                    maintenance_attempted=attempted, manual_reconcile_required=reconcile,
                    error_code='operator-rejected-inspect-private-journals',
                    frames=chain[0]['frames'], exception_chain=chain)
