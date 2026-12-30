import unittest
from datetime import date
from verify import audit, reconcile


class AuditTest(unittest.TestCase):
    def test_missing_or_conflicting_never_passes(self):
        values = {'2024-01-02': 100}
        for end, ref in [(2, {}), (2, {'2024-01-02': 101}), (3, values)]:
            result = audit('IVV', values, date(2024,1,1), date(2024,1,end), ref, None)
            self.assertFalse(result['verified'])

    def test_new_scale_is_not_overwritten(self):
        values = {'2024-07-05': 1485.73999}
        reconcile('600519.SS', values, {})
        self.assertEqual(values['2024-07-05'], 1453)
        values['2024-07-05'] = 740
        reconcile('600519.SS', values, {})
        self.assertEqual(values['2024-07-05'], 740)
