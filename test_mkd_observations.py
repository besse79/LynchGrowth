import io
import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from mkd_observations import observed_history

class TestMkdObservations(unittest.TestCase):
    def test_read_only_provenance(self):
        iid = "11111111-1111-1111-1111-111111111111"
        args = dict(currency="USD", mic="XNAS", start=date(2025,1,1), end=date(2025,1,2), as_of=datetime(2025,1,4,tzinfo=timezone.utc))
        doc = dict(instrument_id=iid, paper_eligible=False, point_in_time_verified=False,
                   instrument_identity={"instrument_id": iid, "provider": "yahoo", "symbol": "TEST",
                       "mic": "XNAS", "currency": "USD", "valid_from": "2020-01-01", "valid_to": None},
                   items=[dict(date="2025-01-02", observed_at="2025-01-03T12:00:00Z",
                       first_available_at="2025-01-03T12:00:00Z", published_at="2025-01-03T11:00:00Z",
                       ingested_at="2025-01-03T12:01:00Z", provider="yahoo", revision=1,
                       currency="USD", quality_status="staged_unverified", open=10, high=12,
                       low=9, close=11, volume=100)])
        with patch("mkd_observations.urlopen", return_value=io.BytesIO(json.dumps(doc).encode())) as request:
            self.assertEqual(observed_history(iid, **args), doc)
            self.assertTrue(request.call_args.args[0].startswith("http://127.0.0.1:8100/v1/observations/bars?"))
        doc["paper_eligible"] = True
        with patch("mkd_observations.urlopen", return_value=io.BytesIO(json.dumps(doc).encode())):
            with self.assertRaises(ValueError):
                observed_history(iid, **args)
        with patch("mkd_observations.urlopen") as request:
            with self.assertRaises(ValueError):
                observed_history(iid, **{**args, "currency":"GBP"})
            request.assert_not_called()
