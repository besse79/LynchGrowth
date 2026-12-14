"""Acceptance checks use actual captured research, never generated signals."""
import json
import os
from pathlib import Path
import unittest
from datetime import datetime, timezone
from forward_close import entry, ready, after_signal, execute, close
from observed_fx import observed_rate


class CloseTests(unittest.TestCase):
    def test_isolation(self):
        class Wrong:
            class info:
                dbname = 'market_data_hub'
        with self.assertRaises(ValueError):
            close(Wrong(), None, None, True)

    def test_never_trade_without_signal(self):
        class Empty:
            def mark_to_market(self, **args):
                return args
        result = execute(Empty(), {}, {}, {'cash_eur':'500', 'positions':[]},
                         datetime.now(timezone.utc), True)
        self.assertEqual((result['pending'],result['fills'],result['valuation']['marks']),({},[],[]))

    @unittest.skipUnless(os.getenv('LG_ACCEPTANCE_SCAN'), 'requires an actual scan')
    def test_observed_scan(self):
        report = json.loads(Path(os.environ['LG_ACCEPTANCE_SCAN']).read_text())
        self.assertTrue(report['ranking'])
        for row in report['ranking']:
            self.assertFalse(entry(row, row, datetime.fromisoformat(report['as_of'])))
            self.assertFalse(entry(None, row, datetime.fromisoformat(report['as_of'])))
            self.assertFalse(after_signal(report['as_of'], row))
            self.assertFalse(ready(row))
        asof = datetime.fromisoformat(report['as_of'])
        self.assertEqual(observed_rate(asof.date(), asof)['fx_source'], 'ECB')
