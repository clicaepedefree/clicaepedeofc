"""Read-only inventory, never approved pins or authorization to mutate.

Wire ProductionRead(FixedSystemctlRunner(), UnitFiles()) in an independently
supervised process. This function only calls read, twice; callers must bound
the whole process because individual I/O deadlines do not bound the aggregate.
Matching observations detect drift, not continuous exclusion of other writers.
"""
from dataclasses import asdict
import time

from maintenance_fence import TIMERS, TimerSnapshot, TimerState, hex_pin, require


def _validated(value):
    require(type(value) is TimerSnapshot and type(value.states) is tuple
            and len(value.states) == len(TIMERS)
            and value.whatsapp_timer_off is True and value.worker_off is True,
            'inventory-not-paused')
    for name, row in zip(TIMERS, value.states):
        require(type(row) is TimerState and row.name == name and hex_pin(row.pin)
                and type(row.active) is bool and row.idle is True,
                'inventory-shape-or-active-job')
    return value


def collect(reader):
    before = _validated(reader.read())
    after = _validated(reader.read())
    require(after == before, 'inventory-drift')
    return {'schema': 1, 'kind': 'readonly-timer-inventory',
            'observed_at_epoch': time.time(),
            'states': [asdict(state) for state in after.states],
            'whatsapp_timer_off': True, 'worker_off': True,
            'pins_approved': False, 'cutover_authorized': False,
            'external_writer_exclusion_proven': False,
            'services_changed': False, 'timers_changed': False}
