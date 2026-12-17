"""Private offline fixtures. No network calls, scanner or ledger."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import gzip
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from daily_pipeline import _mapping_for_scan
from issuer_job import _package
from issuer_producer import CONSTITUENTS, NASDAQ, Fresh, NoRedirect, _window, prepare
from issuer_sources import profile
from mkd_sec_universe import SEC_TICKERS_URL
from sec_download import SEC_URL
from test_issuer_coverage import evidence, one_session
from test_score_evidence import accounting


def raw(doc):
    return json.dumps(doc).encode()


class ProducerTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.inbox = self.directory / "issuer-inbox"
        self.inbox.mkdir(mode=0o700)
        (self.inbox / "enabled").write_text("RESEARCH_ONLY\n")
        self.sources = self.directory / "events"
        (self.sources / "issuer-alerts").mkdir(parents=True)
        self.work = self.directory / "private"
        self.work.mkdir(mode=0o700)
        self.now = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
        self.stamp = self.now.isoformat()
        example = evidence()
        self.market = dict(example["archive"]["rows"][0]["market"])
        self.market.pop("reason")
        self.market.pop("sec_ticker_matches")
        self.iid = self.market["instrument_id"]
        self.history = example["capture"]["rows"][self.iid]["history"]
        self.history["as_of"] = self.stamp
        self.facts = accounting()[1]
        self.facts["cik"] = 123
        filings = self.facts["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
        self.recent = dict(accessionNumber=[r["accn"] for r in filings],
                           acceptanceDateTime=[r["filed"]+"T19:00:00Z" for r in filings],
                           form=["10-K"]*4, filingDate=[r["filed"] for r in filings])
        self.doc = dict(cik="0000000123", name="Test Entity Inc", tickers=["ABC"], exchanges=["Nasdaq"],
                        filings={"recent": self.recent})
        self.submeta = dict(provider="SEC", issuer=self.doc["name"], cik=123,
                            reference_members=[{k:self.market[k] for k in ("symbol","mic","instrument_id")}],
                            url="https://data.sec.gov/submissions/CIK0000000123.json", reference_sha256="b"*64)
        self.chart = dict(meta=dict(symbol="ABC", currency="USD", instrumentType="EQUITY",
                                    exchangeTimezoneName="America/New_York", exchangeName="NMS"),
                          indicators={"quote":[dict(open=[59], high=[61], low=[58], close=[60], volume=[100])]},
                          timestamp=[int(datetime(2026,12,9,15,tzinfo=timezone.utc).timestamp())])
        self.qmeta = dict(self.market, quality="staged_unverified", adjustment="no additional adjustment",
                          events=[], url=("https://query1.finance.yahoo.com/v8/finance/chart/ABC?"
                          "period1=1748945418&period2=1797329418&interval=1d&events=div%2Csplits%2CcapitalGains"))
        self.content = {
            NASDAQ:b"Symbol|Security Name|Listing Exchange|Nasdaq Traded|ETF|Test Issue\nABC|Test Entity Inc. - Common Stock|Q|Y|N|N\n",
            CONSTITUENTS:b"Symbol,Security,CIK\nABC,Test Entity,123\n",
            SEC_TICKERS_URL:raw([dict(cik_str=123,ticker="ABC",title="Test Entity Inc.")]),
            SEC_URL.format(cik=123):raw(self.facts),
        }
        self.requests = []
        self.archive_files()

    def archive_files(self):
        pair = ((self.sources/"issuer-alerts"/"123.json", self.doc, self.submeta),
                (self.sources/(self.iid+".json"), {"chart":{"result":[self.chart]}}, self.qmeta))
        for path, doc, meta in pair:
            payload = raw(doc)
            data = dict(observed_at=self.stamp, complete=False, paper_eligible=False, sha256=sha256(payload).hexdigest())
            data.update(meta)
            path.write_bytes(raw(data))
            path.with_suffix(".json.gz").write_bytes(gzip.compress(payload))

    def read(self, name, url, *, sec=False):
        self.requests.append((url, sec))
        data = self.content[url]
        return data, dict(observed_at=self.stamp, sha256=sha256(data).hexdigest())

    def universe(self, when):
        return dict(as_of=when.isoformat(), items=[self.market], paper_eligible=False, identity_only=True)

    def prepare(self):
        with patch("issuer_job.datetime") as clock:
            clock.now.return_value = self.now
            return prepare(self.directory, self.sources, self.work, self, self.now.date(),
                           universe=self.universe, history=lambda *a, **k:self.history,
                           calendar=one_session, pause=lambda _:None, clock=lambda:self.now)

    def test_end_to_end_offline_and_actual_receipt(self):
        result = self.prepare()
        self.assertEqual((result["captured"],result["peg"]),(1,1))
        self.assertFalse(result["paper_eligible"])
        self.assertEqual(self.requests, [(NASDAQ,False),(CONSTITUENTS,False),
                                          (SEC_TICKERS_URL,True),(SEC_URL.format(cik=123),True)])
        package,_ = _package(self.directory,self.now+timedelta(minutes=1))
        issuer = package["archive"]["rows"][0]
        self.assertEqual(issuer["profile"]["observed"],self.stamp)
        self.assertEqual(issuer["profile"]["latest_acceptance"],"2026-02-01T19:00:00+00:00")
        self.assertFalse(issuer["quote"]["event_coverage_verified"])
        self.assertFalse((self.directory/"latest.json").exists())
        self.assertFalse((self.directory/"forward.json").exists())

    def test_wrong_date_digest_and_conflicting_bar_keep_the_previous_manifest(self):
        manifest=self.inbox/"ready.json"
        manifest.write_bytes(b"untouched")
        self.submeta["observed_at"]="2026-12-09T14:00:00Z"
        self.archive_files()
        with self.assertRaisesRegex(ValueError,"stale archive"):
            self.prepare()
        self.submeta["observed_at"]=self.stamp
        self.archive_files()
        (self.sources/"issuer-alerts"/"123.json.gz").write_bytes(gzip.compress(b"{}"))
        with self.assertRaisesRegex(ValueError,"digest"):
            self.prepare()
        self.archive_files()
        self.history["items"][0]["close"]=61
        with self.assertRaisesRegex(ValueError,"PRICE_BASIS"):
            self.prepare()
        self.assertEqual(manifest.read_bytes(),b"untouched")

    def test_split_or_missing_split_request_blocks(self):
        self.chart["events"]={"splits":{"123":{"date":123,"numerator":2,"denominator":1}}}
        self.archive_files()
        with self.assertRaisesRegex(ValueError,"contradictory"):
            self.prepare()
        self.qmeta["events"]=[dict(kind="splits",provider_key="123",values=self.chart["events"]["splits"]["123"])]
        self.archive_files()
        with self.assertRaisesRegex(ValueError,"no eligible evidence"):
            self.prepare()
        self.qmeta["url"]=self.qmeta["url"].replace("splits","other")
        self.archive_files()
        with self.assertRaisesRegex(ValueError,"split request"):
            self.prepare()
        self.assertFalse((self.inbox/"ready.json").exists())

    def test_conflicting_eps_blocks_only_the_issuer_and_keeps_provenance(self):
        from issuer_sources import sec_annual_eps
        eps = sec_annual_eps(self.facts, "USD", "2026-12-08")
        args = (self.facts, self.recent, dict(day="2026-12-09", close=60),
                123, self.stamp, "a"*64, self.stamp)
        conflict = dict(eps[-1], eps=eps[-1]["eps"] + 1)
        with patch("issuer_sources.sec_annual_eps", return_value=[conflict] + eps):
            self.assertEqual(profile(*args), dict(cik=123, observed=self.stamp, source_sha256="a"*64,
                                                  profile_state="CONFLICTING_ANNUAL_EPS"))
        with patch("issuer_sources.evaluate_history", side_effect=ValueError("currency mismatch")):
            with self.assertRaisesRegex(ValueError, "currency mismatch"):
                profile(*args)

    def test_company_facts_cik_requires_exact_identity(self):
        def read(value, expected=123):
            return profile(dict(self.facts, cik=value), self.recent,
                           dict(day="2026-12-09", close=60), expected,
                           self.stamp, "a"*64, self.stamp)
        self.assertEqual(read("123"), read(123))
        self.assertEqual(read("0000000123"), read(123))
        for value in (None, "0123", "0000000124", "00000000123", "000000012 ", "123 ", "１２３", "+123", 123.0, 124, "124"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "identity conflict"):
                read(value)
        for value, expected in ((True, 1), (0, 0), (123, "123"), ("10000000000", 10**10)):
            with self.assertRaisesRegex(ValueError, "identity conflict"):
                read(value, expected)

    def test_unknown_or_post_session_acceptance_cannot_supply_a_ratio(self):
        self.recent["acceptanceDateTime"][-1]="2026-12-09T00:01:00Z"
        p=profile(self.facts,self.recent,dict(day="2026-12-09",close=60),123,self.stamp,"a"*64,self.stamp)
        self.assertEqual(p["profile_state"],"SEC_ACCEPTANCE_UNPROVEN")
        self.assertNotIn("eps_acc",p)

    def test_window_rejects_late_invocation_or_relabeling(self):
        with self.assertRaises(ValueError):
            _window(self.now.date(),self.now+timedelta(minutes=25))
        with self.assertRaises(ValueError):
            _window(self.now.date()+timedelta(days=1),self.now)

    def test_no_external_redirect_or_alternate_path(self):
        with self.assertRaises(ValueError):
            NoRedirect().redirect_request()
        feed=Fresh(self.work,self.now.date(),"Private Contact test@example.com")
        with patch("issuer_producer._now",return_value=self.now):
            with self.assertRaises(ValueError):
                feed.read("../file",NASDAQ)
            with self.assertRaises(ValueError):
                feed.read("tickers",SEC_URL.format(cik=123),sec=True)

    def test_contact_header_scope(self):
        feed=Fresh(self.work,self.now.date(),"Private Contact test@example.com")
        response=io.BytesIO(b"fixture")
        response.geturl=lambda:NASDAQ
        response.status=200
        with patch("issuer_producer._now",return_value=self.now), patch.object(feed.opener,"open",return_value=response) as op:
            feed.read("nasdaq",NASDAQ)
            self.assertNotIn("test@example.com",op.call_args.args[0].get_header("User-agent"))
            with self.assertRaises(ValueError):
                feed.read("123",NASDAQ,sec=True)

    def test_staged_review_refreshes_yesterdays_cache_without_relabeling_on_failure(self):
        prior=dict(cached=True,fetched_at="2026-12-09T14:00:01Z")
        current=dict(cached=False,fetched_at=self.stamp)
        (self.inbox/"ready.json").write_bytes(raw(dict(received_at=self.stamp)))
        for outcome,expected in [(current,current),(OSError(),prior)]:
            with patch("daily_pipeline.fetch_sec_ticker_records",side_effect=[prior,outcome]) as fetch:
                self.assertEqual(_mapping_for_scan("agent","dir",self.directory,self.now),expected)
                self.assertTrue(fetch.call_args.kwargs["refresh"])
        (self.inbox/"ready.json").unlink()
        with patch("daily_pipeline.fetch_sec_ticker_records",return_value=prior) as fetch:
            self.assertEqual(_mapping_for_scan("agent","dir",self.directory,self.now),prior)
            fetch.assert_called_once()
