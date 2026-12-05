from dataclasses import replace
import unittest
from unittest.mock import Mock

import maintenance_inventory as inventory
from maintenance_fence import TIMERS, TimerSnapshot, TimerState, Rejected


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.good = TimerSnapshot(tuple(TimerState(name, 'a' * 64, True, True)
                                  for name in TIMERS), True, True)

    def test_two_observations_are_not_exclusion_or_approved_pins(self):
        reader = Mock()
        reader.read.return_value = self.good
        value = inventory.collect(reader)
        self.assertEqual(reader.read.call_count, 2)
        self.assertEqual(len(value['states']), 6)
        for flag in ('pins_approved', 'cutover_authorized', 'external_writer_exclusion_proven',
                     'services_changed', 'timers_changed'):
            self.assertIs(value[flag], False)
        reader.start.assert_not_called()
        reader.stop.assert_not_called()

    def test_configuration_state_or_inventory_drift_rejects(self):
        for change in (replace(self.good.states[0], pin='b' * 64),
                       replace(self.good.states[0], active=False)):
            later = replace(self.good, states=(change,) + self.good.states[1:])
            reader = Mock()
            reader.read.side_effect = [self.good, later]
            with self.assertRaisesRegex(Rejected, 'inventory-drift'):
                inventory.collect(reader)

    def test_incomplete_truthy_running_job_or_worker_on_is_not_observation(self):
        row = self.good.states[0]
        bad = [replace(self.good, worker_off=1), replace(self.good, whatsapp_timer_off=False),
               replace(self.good, states=self.good.states[:-1])]
        for changed in (replace(row, idle=False), replace(row, active=1),
                        replace(row, name='other'), replace(row, pin='bad')):
            bad.append(replace(self.good, states=(changed,) + self.good.states[1:]))
        for value in bad:
            with self.subTest(value=value), self.assertRaises(Rejected):
                inventory.collect(Mock(read=Mock(return_value=value)))


if __name__ == '__main__':
    unittest.main()
