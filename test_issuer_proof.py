from unittest import TestCase
from copy import deepcopy
from issuer_proof import alias_study, review_aliases


AS_OF = "2026-12-10T12:00:00Z"


def record():
    iid = "00000000-0000-0000-0000-000000000001"
    return dict(
        market=dict(reason="SEC_ISSUER_NAME_MISMATCH", status="active", asset_type="stock",
                    currency="USD", provider="yahoo", symbol="ABC", mic="XNAS",
                    instrument_id=iid, name="Test Entity", valid_from="2026-11-30T12:00:00Z",
                    valid_to=None, sec_ticker_matches=[dict(cik=123, ticker="ABC", title="Test Entity Inc.")]),
        submissions=dict(cik=123, observed_at=AS_OF, tickers=["ABC"], exchanges=["Nasdaq"],
                         url="https://data.sec.gov/submissions/CIK0000000123.json",
                         name="Test Entity Inc", sha256="a"*64),
        constituent=dict(CIK="123", Symbol="ABC", Security="Test Entity"),
        listing={"Symbol":"ABC","ETF":"N","Test Issue":"N","Nasdaq Traded":"Y",
                 "Listing Exchange":"Q","Security Name":"Test Entity, Inc. - Common Stock"},
        listing_observed_at=AS_OF, constituent_observed_at=AS_OF,
        listing_sha256="b"*64, constituent_sha256="c"*64,
        quote=dict(instrument_id=iid, symbol="ABC", mic="XNAS", currency="USD",
                   quality="staged_unverified", split_review_clear=True, day="2026-12-09",
                   observed_at=AS_OF, close=60),
        profile=dict(cik=123, eps_acc="sample-filing", from_check="2026-12-08",
                     latest_acceptance="2026-12-07T21:00:00Z", observed=AS_OF,
                     eps=3, eps_growth=25, sales_growth=10, stability=6, category="FAST_GROWER"))


class AliasProofTests(TestCase):
    def test_exact_independent_evidence_never_grants_confirmation(self):
        result = alias_study([record()], as_of=AS_OF)
        self.assertEqual(result["peg_count"], 1)
        self.assertNotIn("ranking", result)
        row = result["rows"][0]
        self.assertFalse(row["identity_confirmed"])
        self.assertFalse(row["paper_eligible"])
        self.assertEqual(row["peg"], .8)
        self.assertEqual(row["score"], 43.6667)

    def test_ambiguity_foreign_listing_and_timing(self):
        for key, field, value in [
            ("listing", "Security Name", "Test Entity, Inc. Preferred Stock"),
            ("listing", "Security Name", "Test Entity Partners Inc Common Stock"),
            ("submissions", "exchanges", ["NYSE"]),
            ("submissions", "observed_at", "2026-12-11T00:00:00Z"),
            ("constituent", "CIK", 999),
            ("market", "valid_to", AS_OF),
        ]:
            with self.subTest(field=field):
                row = record()
                row[key][field] = value
                self.assertNotEqual(review_aliases([row], as_of=AS_OF)[0]["reason"],
                                    "ALIAS_CORROBORATED_FOR_RESEARCH")

    def test_multiple_listings_and_unsupported_data_remain_blocked(self):
        row = record()
        other = deepcopy(row)
        other["market"]["instrument_id"] = "00000000-0000-0000-0000-000000000002"
        study = alias_study([row, other], as_of=AS_OF)
        self.assertEqual(study["reasons"], {"DUPLICATE_ISSUER_OR_LISTING": 2})
        self.assertEqual(study["peg_count"], 0)
        row["quote"]["split_review_clear"] = False
        self.assertEqual(alias_study([row], as_of=AS_OF)["peg_count"], 0)
        row = record()
        row["profile"]["latest_acceptance"] = "2026-12-09T01:00:00Z"
        self.assertEqual(alias_study([row], as_of=AS_OF)["peg_count"], 0)
