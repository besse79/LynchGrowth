import unittest
from datetime import date, timedelta
from research_v13 import scan, digest, PRODUCT, dashboard

def panel(names=('B','LG','W','QE'),count=256):
    f=dict(calendar=[],days=[],market='EUR',scope='common',basis='raw+gross_ex',
           calibration_end='2025-01-01',freeze='2025-01-02T00:00Z',
           policy='fixture',universes={k:['TEST'] for k in names},
           currency={'TEST':'EUR','EXSA.DE':'EUR'},research_only=True,engine_hash=None)
    day=date(2025,1,6)
    for i in range(count):
        s=str(day)
        f['calendar'].append(s)
        close=s+'T17:00Z'
        price=100+i*.2 if i<count-2 else 50
        q=dict(raw=price,known=close,gross_ex=int(i==3),open=price,low=price-1,
               evidence=dict(quality_status='staged_unverified',
               market_source='MKD_OBSERVED',market_date=s,market_published_at=close,
               market_observed_at=close,expected_sessions_after_market=[],
               fundamentals_filed_at='2024-12-01',currency='EUR'))
        d=dict(date=s,close=close,opened=s+'T09:00Z',week_end=day.weekday()==4,
               regime='risk_on',regime_known=f['freeze'],actions_complete=True,pieces={},
               quotes={'TEST':q,'EXSA.DE':dict(raw=100,known=close,gross_ex=0)})
        for n in ('B','LG'):
            facts=dict(symbol='TEST',source='fixture',currency='EUR',filed='2024-12-01T10:00Z',
                       observed='2024-12-02T10:00Z')
            if n=='B':
                facts.update(fcf=[20]*5,discount=.1,terminal=.02,cash=0,debt=0,
                             shares=1,quality=4,filing_id='fixture')
            else:
                facts.update(category='fast_grower',metrics=dict(stable_eps_years=8),
                             eps=25,prior_eps=20,sales=120,prior_sales=100)
            d['pieces'][n]={'TEST':dict(facts=facts,sha256=digest(facts))}
        f['days'].append(d)
        if i>=252:
            q['review']=dict(accepted=True,id='fixture',known=close,
                window=digest(['TEST',[(v['date'],v['quotes']['TEST']['raw']) for v in f['days'][-253:]]]))
        day+=timedelta(days=3 if day.weekday()==4 else 1)
    return f



class PrivateScan(unittest.TestCase):
    def test_path(self):
        f = panel((PRODUCT,))
        audit = scan(f)
        self.assertEqual(scan(f), audit)
        self.assertFalse(audit['paper'])
        orders = [o for t in audit['trace'] for o in t['orders']]
        self.assertGreater(orders[0]['quantity'], 0)
        self.assertEqual(sum(o['quantity'] for o in orders), 0)
        self.assertEqual(audit['trace'][-1]['account']['positions'], {})
        f['research_only'] = False
        with self.assertRaises(ValueError):
            scan(f)

    def test_interface(self):
        import json
        import subprocess
        f = panel((PRODUCT,))
        cmd = ['python3', '-B', '-c', "import json,sys,research; print(json.dumps(research.screen({'private_v13':json.load(sys.stdin)})))"]
        raw = subprocess.check_output(cmd, input=json.dumps(f), text=True, timeout=30)
        self.assertEqual(json.loads(raw)['trace'], scan(f)['trace'])
        f['days'][0]['quotes']['TEST']['known'] = f['days'][1]['close']
        with self.assertRaises(ValueError):
            scan(f)

    def test_running_costs_and_drawdown(self):
        rows = scan(panel((PRODUCT,)))['trace']
        peak = 500
        fills = []
        for row in rows:
            a = row['account']
            peak = max(peak, a['nav'])
            self.assertAlmostEqual(a['drawdown'], a['nav']/peak - 1)
            for order in row['orders']:
                self.assertEqual(order['filled'][:10], row['date'])
                fills.append(order)
            for key in ('fee', 'slippage', 'fx_cost'):
                self.assertAlmostEqual(a['cumulative_costs'][key], sum(o[key] for o in fills))
        self.assertTrue(fills)

    def test_statement(self):
        report = scan(panel((PRODUCT,)))
        self.assertIn('aucune séance', dashboard({}))
        report['trace'][0]['notes']['TEST'] = 'blocked <script>'
        page = dashboard(report)
        self.assertIn('Pièces incomplètes', page)
        self.assertNotIn('<script>', page)
        cash = 500
        for row in report['trace']:
            for order in row['orders']:
                cash -= order['quantity'] * order['price_local'] * order['eur_rate']
                cash -= order['fee'] + order['slippage'] + order['fx_cost']
            self.assertAlmostEqual(cash, row['account']['cash'])

    def test_daily_bridge(self):
        prior = 500
        for row in scan(panel((PRODUCT,)))['trace']:
            a = row['account']
            self.assertAlmostEqual(prior + a['daily_net'], a['nav'])
            self.assertAlmostEqual(a['cash']+a['invested']+a['accrued'], a['nav'])
            self.assertAlmostEqual(a['daily_cost'], sum(o[k] for o in row['orders']
                                   for k in ('fee','slippage','fx_cost')))
            prior = a['nav']
