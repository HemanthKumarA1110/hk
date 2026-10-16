from trading_shared.broker.angel_one.reports import (
    REPORT_CATALOG,
    build_charge_orders_from_trades,
    build_reports_payload,
    empty_reports_payload,
    normalize_pnl_positions,
)


def test_catalog_marks_unavailable_sections():
    by_id = {item["id"]: item for item in REPORT_CATALOG}
    assert by_id["statement_ledger"]["available"] is False
    assert by_id["trading_insights"]["available"] is False
    assert by_id["trades_and_charges"]["available"] is True
    assert by_id["order_history"]["available"] is True
    assert by_id["profit_and_loss"]["available"] is True
    assert by_id["fund_transactions"]["available"] is True
    assert by_id["download_reports"]["available"] is True


def test_empty_reports_fail_closed():
    payload = empty_reports_payload(connected=False, message="Broker not connected")
    assert payload["connected"] is False
    assert payload["message"] == "Broker not connected"
    assert payload["order_history"]["orders"] == []
    assert payload["fund_transactions"]["historical_available"] is False
    assert payload["downloads"]["official_statements_available"] is False


def test_normalize_pnl_positions_keeps_flat_with_realised():
    rows = [
        {
            "tradingsymbol": "SBIN-EQ",
            "netqty": "0",
            "buyqty": "10",
            "sellqty": "10",
            "realised": "120.5",
            "unrealised": "0",
            "pnl": "120.5",
            "producttype": "INTRADAY",
            "exchange": "NSE",
        }
    ]
    out = normalize_pnl_positions(rows)
    assert len(out) == 1
    assert out[0]["symbol"] == "SBIN-EQ"
    assert out[0]["qty"] == 0
    assert out[0]["realised"] == 120.5


def test_build_charge_orders_from_trades():
    trades = [
        {
            "tradingsymbol": "SBIN-EQ",
            "symboltoken": "3045",
            "transactiontype": "BUY",
            "quantity": "2",
            "price": "750",
            "exchange": "NSE",
            "producttype": "INTRADAY",
        },
        {"tradingsymbol": "NO-TOKEN", "quantity": "1", "price": "10"},
    ]
    orders = build_charge_orders_from_trades(trades)
    assert len(orders) == 1
    assert orders[0]["token"] == "3045"
    assert orders[0]["quantity"] == "2"


def test_build_reports_payload_from_angel_responses():
    payload = build_reports_payload(
        orders_resp={
            "status": True,
            "data": [
                {
                    "orderid": "1",
                    "tradingsymbol": "SBIN-EQ",
                    "transactiontype": "BUY",
                    "quantity": "1",
                    "filledshares": "1",
                    "price": "100",
                    "status": "complete",
                    "producttype": "INTRADAY",
                }
            ],
        },
        trades_resp={
            "status": True,
            "data": [
                {
                    "fillid": "f1",
                    "orderid": "1",
                    "tradingsymbol": "SBIN-EQ",
                    "transactiontype": "BUY",
                    "quantity": "1",
                    "price": "100",
                    "producttype": "INTRADAY",
                    "exchange": "NSE",
                }
            ],
        },
        positions_resp={
            "status": True,
            "data": [
                {
                    "tradingsymbol": "SBIN-EQ",
                    "netqty": "0",
                    "realised": "25",
                    "unrealised": "0",
                    "pnl": "25",
                    "producttype": "INTRADAY",
                }
            ],
        },
        holdings_resp={
            "status": True,
            "data": {
                "holdings": [
                    {
                        "tradingsymbol": "ITC-EQ",
                        "quantity": "2",
                        "averageprice": "400",
                        "ltp": "420",
                        "profitandloss": "40",
                        "pnlpercentage": "5",
                    }
                ],
                "totalprofitandloss": 40,
                "totalpnlpercentage": 5,
            },
        },
        funds_resp={"status": True, "data": {"availablecash": "10000", "net": "9500"}},
        charges_resp={
            "status": True,
            "data": {
                "summary": {"total_charges": 1.5, "trade_value": 100},
                "charges": [{"total_charges": 1.5}],
            },
        },
    )
    assert payload["connected"] is True
    assert len(payload["order_history"]["orders"]) == 1
    assert len(payload["trades_and_charges"]["trades"]) == 1
    assert payload["trades_and_charges"]["charges_available"] is True
    assert payload["profit_and_loss"]["positions_pnl"] == 25
    assert payload["profit_and_loss"]["holdings_pnl"] == 40
    assert payload["profit_and_loss"]["total_pnl"] == 65
    assert payload["fund_transactions"]["funds"]["availablecash"] == 10000.0
    assert payload["fund_transactions"]["historical_available"] is False
