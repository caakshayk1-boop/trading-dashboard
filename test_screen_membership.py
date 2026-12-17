import unittest
from datetime import date, timedelta
import stock_screen as s


class MembershipTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 17)
        self.core = [dict(symbol='AAA', isin='INE111A01010')]
        self.saved = dict(membership_date='2026-12-16', price_date='2026-12-17',
                          rows=[dict(sym='BBB', isin='INE222A01010', price=129.4, q=99)])

    def test_reuse_only_identity(self):
        self.saved['rows'].extend([
            dict(sym='BBB', isin='INE333A01010'), dict(sym='ABC', isin='INE222A01010'),
            dict(sym='AAA', isin='INE444A01010'), dict(sym='ABC', isin='INE111A01010'),
            dict(sym='bad!', isin='INE999A01010'), None])
        records, stamp = s.prior_membership(self.core, self.saved, self.day, 1)
        self.assertEqual(stamp, '2026-12-16')
        self.assertEqual(records, [dict(symbol='BBB', isin='INE222A01010', name='BBB',
                                        industry='', tier='', ext=True)])

    def test_no_expired_future_or_partial_membership(self):
        for t in (self.day + timedelta(days=14), self.day - timedelta(days=2)):
            self.assertEqual(s.prior_membership(self.core, self.saved, t, 1), ([], None))
        self.assertEqual(s.prior_membership(self.core, self.saved, self.day, 2), ([], None))
        self.saved['is_fallback'] = True
        self.assertEqual(s.prior_membership(self.core, self.saved, self.day, 1), ([], None))
