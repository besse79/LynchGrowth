"""Append-only research observations from closed LynchGrowth matrices. No order path."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from math import isclose, isfinite

from issuer_job import _read, _utc
from issuer_tasks import facts
from category_inputs import annual_inputs
from lynch_strategy import score_category
from research import lynch_profile


def quarterly_distribution(document, annual):
    """Only four non-overlapping fiscal quarters in the exact annual filing."""
    totals = {}
    for kind in ("Declared", "CashPaid"):
        concept = "CommonStockDividendsPerShare" + kind
        rows = document["facts"]["us-gaap"].get(concept, {}).get("units", {}).get("USD/shares", [])
        quarters = {}
        for r in rows:
            if (r.get("accn") != annual["accession"] or r.get("filed") != annual["filed"]
                    or r.get("form") not in {"10-K", "10-K/A"}):
                continue
            start, end = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
            if str(start) < annual["period_start"] or str(end) > annual["period_end"]:
                continue
            value = r["val"]
            if (type(value) not in (int, float) or not isfinite(value) or value < 0
                    or not 75 <= (end-start).days <= 104):
                return None
            if (start, end) in quarters and quarters[start, end] != value:
                return None
            quarters[start, end] = value
        if not quarters:
            continue
        days = sorted(quarters)
        if (len(days) != 4 or str(days[0][0]) != annual["period_start"]
                or str(days[-1][1]) != annual["period_end"]
                or any(right[0] - left[1] != timedelta(days=1)
                       for left, right in zip(days, days[1:]))):
            return None
        totals[kind] = sum(Decimal(str(v)) for v in quarters.values())
    if len(set(totals.values())) != 1:
        return None
    return dict(concepts=sorted(totals), annual_usd=float(next(iter(totals.values()))))


# Manually checked notes, exact document pins. USD carrying values only.
NOTES = {
    # Current and noncurrent borrowings, finance leases included.
    "TGT": (27419, "0000027419-26-000016", "tgt-20260131.htm",
             "856e65245426c266b4feecdbc27283847534368bf3903b3eca6e1a96522618df",
             16_456_000_000, None, None),
    # Carrying value after fair value adjustments. No commercial paper.
    "AMGN": (318154, "0000318154-26-000010", "amgn-20251231.htm",
             "e31bc4d4a70b6244a6b796f42e7e6362515e8e53d4164744bece7382e051ad48",
             54_604_000_000, None, None),
    # Note 9 accreted value, excluding face value and fair value.
    "CHTR": (1091667, "0001091667-26-000017", "chtr-20251231.htm",
             "c1a86bb3c63bb872249561f0ca8aaa198610d8c70fbcd9795653b2adcf3778c2",
             94_756_000_000, None, None),
    # Debt reconciliation includes the securitization facility.
    "CPAY": (1175454, "0001175454-26-000018", "flt-20251231.htm",
             "c387d0540fe13cb7e8b522f20795ce05e3418130d1455d7375cfaad49645bfd5",
             10_001_687_000, None, None),
    # Net notes after discount and issue costs, excluding future interest.
    "ADSK": (769397, "0000769397-26-000015", "adsk-20260131.htm",
             "30acc407475a2017a78c5de3851d86cea310fe8c772532377dc5248c8fbe00b1",
             2_483_000_000, None, None),
    # Carrying amount includes commercial paper in long-term debt.
    "CL": (21665, "0000021665-26-000006", "cl-20251231.htm",
             "9f784ffa93febabcb0455872a7b9e032bc993de55be57b77937c9388efc6ee54",
             7_988_000_000, None, None),
    # Ameren consolidated balance sheet, net of issuance costs.
    "AEE": (1002910, "0001002910-26-000009", "aee-20251231.htm",
             "dfbf0b97db8594f4f4fc0f551d5c87a300db736274b3ec9074e5424916312882",
             19_830_000_000, None, None),
    # Consolidated total long-term debt includes redeemable preferred stock once.
    "AWK": (1410636, "0001410636-26-000034", "awk-20251231.htm",
             "9de0c5cbdd68caea9231a2f23bcc9741f5e8f1eb3c3083f75c3a38fb6f7875d1",
             15_847_000_000, None, None),
    # Commercial paper, current maturities and noncurrent carrying value.
    "NDSN": (72331, "0000072331-26-000087", "ndsn-20261031.htm",
             "26a1f36dda77e2571ea8d1838bdb80998b89e127fd013db4c22bb604949fab49",
             1_788_455_000, None, None),
    # Consolidated Southern Company only, notes and securities plus long debt.
    "SO": (92122, "0000092122-26-000006", "so-20251231.htm",
             "556da635289565b62c5bcebe238047191fc7b730e7e688807eaa510b8aa5c191",
             72_591_000_000, None, None),
    # Note 7. Total outstanding at June 30, corroborated by LongTermDebt.
    "JKHY": (779152, "0000779152-26-000067", "jkhy-20260630.htm",
             "90d134b1579bd29fdc3c19f32bdd6facd596b31cf7a0e4d98d83f716bb2e05d7",
             40_000_000, "LongTermDebt", 40_000_000),
    # Note 5. All outstanding notes less unamortized discount and issuance costs.
    "CDNS": (813672, "0000813672-26-000016", "cdns-20251231.htm",
             "40d236db85a3f7f9739e248aebba6153050a9082f6652defee70d404b537ac37",
             2_500_000_000 - 19_850_000, None, None),
    # Five notes, long-term debt table. Require explicit nil short borrowings.
    "CME": (1156375, "0001156375-26-000009", "cme-20251231.htm",
            "0436d1539057fe571e69ce37dea095126498f7bf25cdbce4a0ad3d227c179294",
            498_900_000 + 742_100_000 + 744_600_000 + 744_600_000 + 692_100_000,
            "ShortTermBorrowings", 0),
    # Balance sheet combines short debt and maturities. LongTermDebt excludes both.
    "DRI": (940944, "0000940944-26-000025", "dri-20260531.htm",
            "3f9d8c62cff5554b6b441219def3b759b86c60cfb660f57034977080d5051e34",
            2_331_300_000, None, None),
    # No paper or facility borrowings. Notes net of costs, discount and hedge.
    "ZTS": (1555280, "0001555280-26-000011", "zts-20251231.htm",
            "c31e2812e0837071f4b50184de45a2a1220faccdba7e1d49f123cc69ec774ce8",
            9_042_000_000, None, None),
    # Principal 8,074 less unamortized costs and discounts 61.
    "GD": (40533, "0000040533-26-000006", "gd-20251231.htm",
            "0a280c4eb88997f478a754d3f6e5cae21b51a5ad8e7379ce6cf0c11dcc839b07",
            8_013_000_000, None, None),
    # Debt table, carrying column incl. commercial paper, not fair value.
    "GWW": (277135, "0000277135-26-000011", "gww-20251231.htm",
            "d703d227b0dbd84ee826057b81d6e694714ad90cd67ddf9c9e06d0c3c63c8c7f",
            2_488_000_000, None, None),
    # Five senior notes, net costs. Undrawn revolver at close.
    "ROST": (745732, "0000745732-26-000006", "rost-20260131.htm",
            "4b5df9334b2cdf58f9c8879ce5b7553601894f67841f501774d5bda84274bbe5",
            1_517_606_000, None, None),
    # Debt table includes other borrowings and treasury lock.
    "SNPS": (883241, "0000883241-25-000028", "snps-20251031.htm",
            "56f016005c49be4be0c8985507b2dd9a2f9c13afbc51531d914896057c0f29a9",
            13_484_515_000, None, None),
    # Debt due within and after one year. No paper, revolver or bridge draw.
    "CTAS": (723254, "0000723254-26-000028", "ctas-20260531.htm",
            "9531f2ead725646a6ea10c4ba76cbfd5216f0713c1565622739bf50e81e9e8a6",
            2_428_073_000, None, None),
    # Total debt includes trade receivable facility.
    "MLM": (916076, "0001193125-26-059193", "mlm-20251231.htm",
            "39c7f4e77c504a71b050a51f45de86d24dd3477a6438212b1f3f1beea1f110b3",
            5_323_000_000, None, None),
    # Total debt carrying value, including maturities, not fair value.
    "CMI": (26172, "0000026172-26-000009", "cmi-20251231.htm",
            "5b405beb9224a616036c115897635c82b07bfd616963077261ef5710b6b5713a",
            7_552_000_000, None, None),
    # Consolidated total debt. No credit facility borrowings.
    "HST": (1070750, "0001070750-26-000054", "hst-20251231.htm",
            "4fa88e52bd169cd5a7a9d3e16ed5636d32b0eb0ec01a5b6002d68e6d458a65da",
            5_077_000_000, None, None),
    # Liquidity table, total debt including current portion.
    "GLW": (24741, "0000024741-26-000124", "glw-20251231.htm",
            "0fcce71fea3896602709140bef72a0b16fc86c2f830b81924df67ab032a712f1",
            8_434_000_000, None, None),
    # Total debt including current portion.
    "WM": (823768, "0001104659-26-012049", "wm-20251231x10k.htm",
            "7be47f06c633e79df54ece61396cc5924d9bf437c6736b21f39030790b66bff7",
            22_907_000_000, None, None),
    # Capitalization table reconciles short borrowings and long debt.
    "RTX": (101829, "0000101829-26-000006", "rtx-20251231.htm",
            "1a13a6344cbdea55df573a49327dbea23c36761ad81fb176e1bb1fdff5eaca8d",
            37_904_000_000, None, None),
}

# Only for pinned notes whose scope was checked individually.
COMPONENTS = {
    "TGT": {
        "LongTermDebtAndCapitalLeaseObligationsCurrent": 2_130_000_000,
        "LongTermDebtAndCapitalLeaseObligations": 14_326_000_000,
    },
    "AMGN": {
        "CommercialPaper": 0,
        "LongTermDebtCurrent": 4_599_000_000,
        "LongTermDebtNoncurrent": 50_005_000_000,
    },
    "CHTR": {
        "LongTermDebtCurrent": 750_000_000,
        "LongTermDebtNoncurrent": 94_006_000_000,
    },
    "CPAY": {
        "LongTermDebtCurrent": 3_345_530_000,
        "LongTermNotesAndLoans": 6_656_157_000,
    },
    "ADSK": {
        "NotesPayableCurrent": 0,
        "LongTermNotesPayable": 2_483_000_000,
    },
    "CL": {
        "NotesAndLoansPayableCurrent": 2_000_000,
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 7_986_000_000,
    },
    "AEE": {
        "ShortTermBorrowings": 643_000_000,
        "LongTermDebtCurrent": 973_000_000,
        "LongTermDebtNoncurrent": 18_214_000_000,
    },
    "AWK": {
        "ShortTermBorrowings": 1_588_000_000,
        "LongTermDebtAndCapitalLeaseObligationsCurrent": 1_479_000_000,
        "DebtAndCapitalLeaseObligations": 12_780_000_000,
    },
    "NDSN": {
        "CommercialPaper": 218_500_000,
        "LongTermDebtCurrent": 36_598_000,
        "LongTermDebtNoncurrent": 1_533_357_000,
    },
    "SO": {
        "ShortTermBorrowings": 722_000_000,
        "LongTermDebtAndCapitalLeaseObligationsCurrent": 6_220_000_000,
        "LongTermDebtAndCapitalLeaseObligations": 65_649_000_000,
    },
    "DRI": {
        "LongTermDebtCurrent": 693_600_000,
        "LongTermDebt": 1_637_700_000,
    },
    "ZTS": {
        "LongTermDebtCurrent": 0,
        "LongTermDebtNoncurrent": 9_042_000_000,
    },
    "GD": {
        "DebtCurrent": 1_006_000_000,
        "LongTermDebtNoncurrent": 7_007_000_000,
    },
    "GWW": {
        "LongTermDebtCurrent": 126_000_000,
        "LongTermDebtNoncurrent": 2_362_000_000,
    },
    "ROST": {
        "LongTermDebtCurrent": 499_743_000,
        "LongTermDebtNoncurrent": 1_017_863_000,
    },
    "SNPS": {
        "LongTermDebtCurrent": 22_117_000,
        "LongTermDebtNoncurrent": 13_462_398_000,
    },
    "CTAS": {
        "LongTermDebtCurrent": 998_987_000,
        "LongTermDebtNoncurrent": 1_429_086_000,
    },
    "MLM": {
        "LongTermDebtCurrent": 30_000_000,
        "LongTermDebtNoncurrent": 5_293_000_000,
    },
    "CMI": {
        "DebtInstrumentCarryingAmount": 7_552_000_000,
    },
    "HST": {
        "DebtAndCapitalLeaseObligations": 5_077_000_000,
    },
    "GLW": {
        "DebtCurrent": 804_000_000,
        "LongTermDebtAndCapitalLeaseObligations": 7_630_000_000,
    },
    "WM": {
        "DebtCurrent": 711_000_000,
        "LongTermDebtAndCapitalLeaseObligations": 22_196_000_000,
    },
    "RTX": {
        "ShortTermBorrowings": 204_000_000,
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 37_700_000_000,
    },
}


def _source(folder, name, url, now):
    raw = _read(folder / name, 20_000_000)
    receipt = json.loads(_read(folder / (name + ".receipt"), 2048))
    if (receipt["url"] != url or receipt["sha"] != hashlib.sha256(raw).hexdigest()
            or _utc(receipt["seen"]) > now):
        raise ValueError("unverified supplementary filing")
    return raw, receipt


# Reviewed quarterly declarations (record date, form, cents per common share).
# The annual report confirms the Q4 increase. Do not mix payment dates into this series.
VLTO_2025 = (
    ("03-31", "10-Q", 11, "VLTO2025-04-30", "000196768025000067/vlto-20250404.htm",
     "26260958e83e94308584a02a046b7c20568d52718d6e67db37e2b0844601b7f7"),
    ("06-30", "10-Q", 11, "VLTO2025-07-28", "000196768025000125/vlto-20250704.htm",
     "5026114b63589b0b9ca540db7a16e991df083be13826bace0e14738d09deaebc"),
    ("09-30", "10-Q", 11, "VLTO2025-10-29", "000196768025000136/vlto-20251003.htm",
     "ed3bbbc334d47020b19c52ee0beecf823367b2dcb1cf86b782c6d64ab6ffa62d"),
    ("12-31", "10-K", 13, "VLTO", "000196768026000011/vlto-20251231.htm",
     "bf86045353325da3e422ac4ed5d386ac9bcc569744fc807fd9a4e571db04726c"),
)


def veralto_declarations(folder, doc, annual, now):
    if (int(doc["cik"]) != 1967680 or annual["accession"] != "0001967680-26-000011"
            or annual["period_start"] != "2025-01-01" or annual["period_end"] != "2025-12-31"
            or annual["filed"] != "2026-02-20"):
        return None
    gaap = doc["facts"]["us-gaap"]
    for concept in ("Declared", "CashPaid"):
        units = gaap.get("CommonStockDividendsPerShare" + concept, {}).get("units", {})
        rows = [r for r in units.get("USD/shares", []) if r.get("accn") == annual["accession"]]
        if concept == "CashPaid":
            if rows:
                return None
        elif not rows or any(
                (r.get("start"), r.get("end"), r.get("form"), r.get("filed"), r.get("val"))
                != ("2025-10-01", "2025-12-31", "10-K", annual["filed"], .13) for r in rows):
            return None
    quarters = []
    for day, form, cents, name, path, digest in VLTO_2025:
        url = "https://www.sec.gov/Archives/edgar/data/1967680/" + path
        _, receipt = _source(folder, name+".html", url, now)
        filed = annual["filed"] if form == "10-K" else name[4:]
        if receipt["sha"] != digest or str(_utc(receipt["seen"]).date()) < filed:
            raise ValueError("unverified declaration")
        quarters.append(dict(record_date="2025-"+day, form=form, cents=cents, receipt=receipt))
    return dict(concepts=["Declared"], annual_usd=sum(q["cents"] for q in quarters)/100,
                quarters=quarters)


def debt(folder, symbol, doc, annual, now):
    cik, acc, file, digest, amount, tag, required = NOTES[symbol]
    if (int(doc["cik"]) != cik or annual["accession"] != acc or annual.get("equity_usd", 0) <= 0):
        return None
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{file}"
    _, receipt = _source(folder, symbol+".html", url, now)
    if receipt["sha"] != digest or _utc(receipt["seen"]).date() < date.fromisoformat(annual["filed"]):
        raise ValueError("unreviewed note")
    components = COMPONENTS.get(symbol)
    if components and sum(components.values()) != amount:
        raise ValueError("unbalanced filing")
    checks = components or ({tag: required} if tag else {})
    for concept, expected in checks.items():
        rows = doc["facts"]["us-gaap"].get(concept, {}).get("units", {}).get("USD", [])
        values = [r["val"] for r in rows if r.get("accn") == acc and r.get("end") == annual["period_end"]
                  and r.get("filed") == annual["filed"] and not r.get("start") and r.get("form") == "10-K"]
        if not values or any(type(v) not in (int, float) or v != expected for v in values):
            raise ValueError("inconsistent debt note")
    return dict(usd=amount, receipt=receipt, equity_usd=annual["equity_usd"],
                **({"components_usd": components} if components else {}))


def stability(folder, doc, price_day, now):
    cik = int(doc["cik"])
    prefix = f"CIK{cik:010d}"
    url = "https://data.sec.gov/submissions/"
    raw, receipt = _source(folder, "META.json", url + prefix + ".json", now)
    filings = json.loads(raw)
    if int(filings["cik"]) != cik:
        raise ValueError("issuer changed")
    sheets = [filings["filings"]["recent"]]
    receipts = [receipt]
    for part in filings["filings"]["files"]:
        name = part["name"]
        if not re.fullmatch(prefix + r"-submissions-[0-9]{3}\.json", name):
            raise ValueError("unmatched history")
        body, receipt = _source(folder, name, url+name, now)
        sheets.append(json.loads(body))
        receipts.append(receipt)
    accepted = {}
    for sheet, receipt in zip(sheets, receipts, strict=True):
        for acc, form, filed, timestamp in zip(*(sheet[k] for k in (
                "accessionNumber", "form", "filingDate", "acceptanceDateTime")), strict=True):
            if form in ("10-K", "10-K/A"):
                if acc in accepted or _utc(timestamp) > _utc(receipt["seen"]):
                    raise ValueError("invalid annual filing")
                accepted[acc] = (filed, _utc(timestamp).date().isoformat())
    info = lynch_profile(doc, "USD", str(date.fromisoformat(price_day)-timedelta(days=1)))
    tail = []
    for period in reversed(info["annual_history"]):
        acc = period["accession"]
        if acc not in accepted or accepted[acc][0] != period["filed"] or accepted[acc][1] >= price_day:
            break
        tail.append(period)
    if len(tail) < 5:
        return None
    extra = annual_inputs(dict(info, annual_history=tail[::-1]), doc, "USD")
    if "stable_eps_years" in extra:
        return dict(years=extra["stable_eps_years"], periods=len(tail), receipts=receipts)


def enrich(row, doc, folder, now):
    """Return a separate observation. Never backdate a new filing to the old close."""
    if row["paper_eligible"] is not False or row["score"] is not None:
        raise ValueError("expected an incomplete research row")
    review = row["review"]
    annual = review["annual_facts"]
    valuation = review["valuation"]
    metrics = dict(valuation["metrics"])
    if (not isclose(valuation["close_usd"]/annual["diluted_eps_usd"], valuation["pe"])
            or not isclose(valuation["pe"]/metrics["eps_growth_pct"], row["peg"])
            or annual["filed"] >= row["price_date"]):
        raise ValueError("stale valuation")
    symbol = row["symbol"]
    evidence = {}
    for key in row["missing_metrics"]:
        if metrics.get(key) is not None:
            raise ValueError("metric already present")
        if key == "dividend_yield_pct":
            r = quarterly_distribution(doc, annual)
            if not r and symbol == "VLTO":
                r = veralto_declarations(folder, doc, annual, now)
            if r:
                metrics[key] = 100*r["annual_usd"]/valuation["close_usd"]
                evidence[key] = r
        elif key == "debt_to_equity" and symbol in NOTES:
            r = debt(folder, symbol, doc, annual, now)
            if r:
                metrics[key] = r["usd"]/r["equity_usd"]
                evidence[key] = r
        elif key == "stable_eps_years" and symbol == "META":
            r = stability(folder, doc, row["price_date"], now)
            if r:
                metrics[key] = r["years"]
                evidence[key] = r
    if evidence:
        scored = score_category(row["category"].lower(), metrics)
        return dict(symbol=symbol, filing=annual["accession"], price_date=row["price_date"],
                    inputs=evidence, metrics=metrics, score=scored["score"],
                    threshold=scored["threshold"], failed_rules=scored.get("failed_rules", []),
                    missing=scored.get("missing_metrics", []), paper_eligible=False)


def generate(matrix_path, inbox, folder, now):
    raw = _read(matrix_path, 8_000_000)
    digest = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    if (matrix_path.stem != digest or data["paper_eligible"] is not False or _utc(data["as_of"]) > now):
        raise ValueError("unverified private matrix")
    lookup = {}
    for file in inbox.glob("*/*.receipt"):
        if file.stem.isdigit() and not file.parent.is_symlink():
            record = json.loads(_read(file, 2048))
            lookup[record["sha256"]] = int(file.stem)
    output = {}
    for key, row in data["rows"].items():
        if not row.get("missing_metrics"):
            continue
        digest_key = row["review"]["digest"]
        doc = facts(inbox, dict(cik=lookup[digest_key], observed=row["facts_observed_at"],
                                source_sha256=digest_key))
        result = enrich(row, doc, folder, now)
        if result:
            output[key] = result
    return dict(matrix=digest, observations=output, paper_eligible=False, execution_authorized=False,
                scope="retrospective_research_only", original_close=data["as_of"])


if __name__ == "__main__":
    import sys
    matrix, inbox, folder = map(Path, sys.argv[1:])
    print(json.dumps(generate(matrix, inbox, folder, datetime.now(timezone.utc)), sort_keys=True,
                     allow_nan=False))
