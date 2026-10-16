from trading_shared.strategies.scalping_desk.broker_sync import (
    broker_flat_exit_mark,
    position_netqty,
    position_row_for_symbol,
    position_sell_avg,
)


def test_position_netqty_treats_zero_string_and_buy_minus_sell():
    assert position_netqty({"netqty": "0"}) == 0
    assert position_netqty({"netqty": "650"}) == 650
    assert position_netqty({"netqty": 0, "buyqty": 650, "sellqty": 650}) == 0
    assert position_netqty({"buyqty": "650", "sellqty": "0"}) == 650


def test_sell_avg_and_row_lookup():
    book = {
        "data": [
            {
                "tradingsymbol": "NIFTY13OCT2622600PE",
                "netqty": "0",
                "sellavgprice": "119.25",
                "buyavgprice": "114.80",
                "realised": "289.25",
            }
        ]
    }
    row = position_row_for_symbol(book, "nifty13oct2622600pe")
    assert row is not None
    assert position_sell_avg(row) == 119.25
    assert position_netqty(row) == 0


def test_broker_flat_exit_prefers_angel_sell_avg_over_fo_tick():
    trade = {"entry": 114.8, "current_ltp": 103.0}
    row = {"netqty": "0", "sellavgprice": "119.25", "realised": "292.5"}
    mark = broker_flat_exit_mark(trade=trade, row=row, fo_ltp=103.2)
    assert mark["exit"] == 119.25
    assert mark["fill_source"] == "broker_sellavg"
    assert mark["broker_realised"] == 292.5


def test_broker_flat_exit_uses_fo_tick_when_row_missing():
    trade = {"entry": 114.8, "current_ltp": 0}
    mark = broker_flat_exit_mark(trade=trade, row=None, fo_ltp=103.2)
    assert mark["exit"] == 103.2
    assert mark["fill_source"] == "fo_tick_on_prune"
    assert mark["broker_realised"] is None
