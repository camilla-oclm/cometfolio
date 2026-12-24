import pytest

from app.models import TxType
from app.services.importer import parse_statement

REVOLUT = """\
Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate
2025-02-03T16:03:32.137000Z,,CASH TOP-UP,,,EUR 800,EUR,1.0000
2025-02-03T16:09:58.274Z,CAT,BUY - MARKET,0.5,USD 340.12,USD 170.06,USD,1.0400
2025-02-03T16:16:16.411000Z,,CASH WITHDRAWAL,,,EUR -800,EUR,1.0000
2025-02-10T17:42:23.548000Z,,STOCKS PROMOTION REWARD,,,USD 5,USD,1.0400
2025-02-10T17:45:35.685Z,GOOG,BUY - MARKET,0.02653224,USD 188.45,USD 5,USD,1.0400
2025-02-24T16:08:08.822Z,WMT,BUY - MARKET,1,USD 95.40,USD 96.60,USD,1.0400
2025-02-24T10:07:44.959Z,TRN1,BUY - MARKET,10,EUR 8.10,EUR 81.15,EUR,1.0000
2025-02-25T08:00:24.096Z,ADS,BUY - MARKET,2.12314225,EUR 47.10,EUR 100,EUR,1.0000
2025-03-10T17:08:58.233Z,CAT,SELL - MARKET,0.25,USD 371.50,USD 92.87,USD,1.0900
2025-03-11T15:25:55.370Z,ADBE,SELL - MARKET,5,USD 410.20,USD 2049.80,USD,1.0900
2025-03-12T19:35:48.507000Z,MSFT,DIVIDEND,,,USD 0.83,USD,1.0900
"""


def test_revolut_cash_rows_become_cash_flows():
    result = parse_statement(REVOLUT)
    flows = result.cash_flows
    assert len(flows) == 3  # top-up, withdrawal, promotion reward
    assert flows[0].amount == 800.0 and flows[0].currency == "EUR"
    assert flows[1].amount == -800.0  # withdrawal keeps its sign
    assert flows[2].amount == 5.0 and flows[2].notes == "Promotion reward"
    assert all(t.ticker for t in result.rows)


def test_revolut_buy_parsed_with_fractional_quantity():
    result = parse_statement(REVOLUT)
    kmb = next(t for t in result.rows if t.ticker == "GOOG")
    assert kmb.type == TxType.BUY
    assert kmb.quantity == pytest.approx(0.02653224)
    assert kmb.price == pytest.approx(188.45)
    assert kmb.date.isoformat() == "2025-02-10"


def test_revolut_fee_inferred_from_total_gap():
    result = parse_statement(REVOLUT)
    wmt = next(t for t in result.rows if t.ticker == "WMT")
    # total 96.60 vs 1 x 95.40 -> 1.20 fee
    assert wmt.fees == pytest.approx(1.20)
    trn = next(t for t in result.rows if t.ticker == "TRN1")
    assert trn.fees == pytest.approx(0.15)


def test_revolut_rounding_gap_is_not_a_fee():
    result = parse_statement(REVOLUT)
    cat_buy = next(t for t in result.rows if t.ticker == "CAT" and t.type == TxType.BUY)
    assert cat_buy.fees == 0.0  # 0.5 x 340.12 == 170.06 exactly
    ads = next(t for t in result.rows if t.ticker == "ADS")
    assert ads.fees == 0.0  # 2.12314225 x 47.10 = 100.0 (sub-cent gap)


def test_revolut_sell_fee_comes_off_proceeds():
    result = parse_statement(REVOLUT)
    adbe = next(t for t in result.rows if t.ticker == "ADBE")
    assert adbe.type == TxType.SELL
    # 5 x 410.20 = 2051.00 vs total 2049.80 -> 1.20 fee
    assert adbe.fees == pytest.approx(1.20)
    cat_sell = next(t for t in result.rows if t.ticker == "CAT" and t.type == TxType.SELL)
    assert cat_sell.fees == 0.0  # 0.25 x 371.50 = 92.875 vs 92.87: rounding


def test_revolut_dividend_total_stored_in_price():
    result = parse_statement(REVOLUT)
    div = next(t for t in result.rows if t.type == TxType.DIVIDEND)
    assert div.ticker == "MSFT"
    assert div.price == pytest.approx(0.83)
    assert div.quantity == 0.0


def test_revolut_eur_tickers_get_mapping_suggestions():
    result = parse_statement(REVOLUT)
    assert result.suggested_mapping.get("ADS") == "ADS.DE"
    assert result.suggested_mapping.get("TRN1") == "TRN.MI"
    # USD tickers are not flagged
    assert "CAT" not in result.suggested_mapping


def test_unknown_foreign_ticker_flagged_with_warning():
    csv_text = (
        "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
        "2026-01-08T15:00:00Z,XYZ9,BUY - MARKET,1,EUR 10,EUR 10,EUR,1.0\n"
    )
    result = parse_statement(csv_text)
    assert result.suggested_mapping.get("XYZ9") == "XYZ9"  # placeholder to edit
    assert any("XYZ9" in w for w in result.warnings)


def test_generic_format_parsed():
    csv_text = (
        "date,ticker,type,quantity,price,fees,notes\n"
        "2025-06-01,VOO,BUY,2,520.10,1.00,first buy\n"
        "2025-07-01,VOO,DIVIDEND,0,3.25,0,\n"
    )
    result = parse_statement(csv_text)
    assert len(result.rows) == 2
    assert result.rows[0].ticker == "VOO"
    assert result.rows[0].fees == pytest.approx(1.0)
    assert result.rows[1].type == TxType.DIVIDEND


def test_unknown_header_warns():
    result = parse_statement("foo,bar\n1,2\n")
    assert result.rows == []
    assert any("Unrecognized" in w for w in result.warnings)


def test_malformed_rows_skipped_with_warnings():
    csv_text = (
        "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
        "not-a-date,AAPL,BUY - MARKET,1,USD 10,USD 10,USD,1.0\n"
        "2026-01-08T15:00:00Z,AAPL,SOMETHING ODD,1,USD 10,USD 10,USD,1.0\n"
        "2026-01-08T15:00:00Z,,BUY - MARKET,1,USD 10,USD 10,USD,1.0\n"
    )
    result = parse_statement(csv_text)
    assert result.rows == []
    assert len(result.warnings) == 3
