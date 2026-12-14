"""Versioned operator boundary. Caller provides frozen, supervised root bindings.

Default mode only observes. This module has no SSH, credentials, discovery,
installation or replay path. A new window and independently approved source
bundle must precede Execute; code publication alone is not such approval.
"""
from pathlib import Path

import maintenance_fence as m
from operational_schedule import Environment


def run_environment(env, *, mode='Preflight', exclusive_window_confirmed=False):
    phase = 'authorization'
    try:
        m.require(type(env) is Environment and mode in ('Preflight', 'Execute'),
                  'entry-scope-required')
        m.require(type(exclusive_window_confirmed) is bool and
                  (mode != 'Execute' or exclusive_window_confirmed),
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
        current = getattr(env, 'phase', phase) if mode == 'Execute' else phase
        exercise = getattr(env, 'exercise', None)
        if current == 'exercise' and exercise is not None:
            current = exercise.phase
        # No exception messages, locals, argv, API payloads or credentials leave
        # this boundary. Source locations aid diagnosis without revealing values.
        frames, tb = [], exc.__traceback__
        library = Path(__file__).resolve().parent
        while tb is not None:
            path = Path(tb.tb_frame.f_code.co_filename)
            if path.is_absolute() and path.parent.resolve() == library:
                frames.append(dict(file=path.name, line=tb.tb_lineno))
            tb = tb.tb_next
        return dict(status='unproven', mode=mode if mode in ('Preflight', 'Execute') else 'invalid',
                    phase=current, production_cutover=False,
                    maintenance_attempted=attempted, manual_reconcile_required=reconcile,
                    error_code='operator-rejected-inspect-private-journals', frames=frames[-8:])
