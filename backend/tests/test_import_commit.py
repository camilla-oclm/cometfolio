"""Coverage for the /api/portfolio/import commit path (review T6).

import_commit had zero tests despite owning three tricky behaviors: the
multiset duplicate dedup (re-importing an overlapping statement is a no-op but
genuine same-day repeats are kept), broker->Yahoo ticker remapping applied on
commit, and the same multiset dedup for cash flows.
"""
from app.models import CashFlow, Transaction
from app.routers.portfolio import import_commit
from app.schemas import ImportRequest

# Revolut-shaped statement the importer understands: one cash top-up and two
# identical same-day CAT buys (genuine repeats, not a duplicate to collapse).
STMT = """\
Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate
2026-01-08T10:00:00Z,,CASH TOP-UP,,,USD 1000,USD,1.0
2026-01-09T10:00:00Z,CAT,BUY - MARKET,1,USD 100,USD 100,USD,1.0
2026-01-09T11:00:00Z,CAT,BUY - MARKET,1,USD 100,USD 100,USD,1.0
"""


def _commit(db, content=STMT, mapping=None):
    return import_commit(ImportRequest(content=content, mapping=mapping or {}), db)


def test_fresh_import_adds_rows_and_flows(db_session):
    res = _commit(db_session)
    assert res.imported == 2  # both same-day repeats kept (multiset, not a set)
    assert res.imported_cash_flows == 1
    assert db_session.query(Transaction).count() == 2
    assert db_session.query(CashFlow).count() == 1


def test_reimport_is_a_noop(db_session):
    _commit(db_session)
    res = _commit(db_session)  # identical statement again
    assert res.imported == 0
    assert res.skipped_duplicates == 2
    assert res.imported_cash_flows == 0
    assert res.skipped_duplicate_flows == 1
    # Nothing duplicated in the DB.
    assert db_session.query(Transaction).count() == 2
    assert db_session.query(CashFlow).count() == 1


def test_partial_overlap_imports_only_the_new_rows(db_session):
    _commit(db_session)  # 2 CAT buys + 1 top-up already present
    extended = STMT + "2026-01-10T10:00:00Z,CAT,BUY - MARKET,2,USD 110,USD 220,USD,1.0\n"
    res = _commit(db_session, content=extended)
    assert res.imported == 1  # only the third buy is new
    assert res.skipped_duplicates == 2
    assert db_session.query(Transaction).count() == 3


def test_ticker_remapping_applied_on_commit(db_session):
    res = _commit(db_session, mapping={"CAT": "CAT.US"})
    assert res.imported == 2
    assert {t.ticker for t in db_session.query(Transaction).all()} == {"CAT.US"}
    # Re-import with the same mapping dedups against the remapped rows.
    res2 = _commit(db_session, mapping={"CAT": "CAT.US"})
    assert res2.imported == 0 and res2.skipped_duplicates == 2
