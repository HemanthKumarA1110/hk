"""Simulated orders from live prices. This module must not place Angel orders."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from trading_shared.models.paper import PaperOrder, PaperTrade, PaperTradingConfigRow

logger = logging.getLogger("trading_shared.paper")

SCALP_INSTRUMENTS = ("nifty50", "banknifty")

DEFAULT_CONFIG: dict[str, float] = {
    "starting_capital": 100_000.0,
    "max_allocation_per_trade": 25_000.0,
    "max_daily_loss": 5_000.0,
    "slippage_pct": 0.05,
    "brokerage_per_order": 20.0,
    "charge_pct": 0.05,
}


def simulate_fill(side: str, price: float, slippage_pct: float) -> float:
    """Marketable price. Buys pay slippage, sells receive less."""
    px = float(price or 0)
    slip = abs(float(slippage_pct or 0)) / 100.0
    if str(side or "BUY").upper() == "SELL":
        return round(px * (1.0 - slip), 2)
    return round(px * (1.0 + slip), 2)


def order_charges(quantity: int, price: float, *, brokerage: float, charge_pct: float) -> tuple[float, float]:
    notional = abs(float(quantity or 0) * float(price or 0))
    brok = round(float(brokerage or 0), 2)
    exch = round(notional * abs(float(charge_pct or 0)) / 100.0, 2)
    return brok, exch


def long_pnl(entry: float, exit_px: float, quantity: int, charges: float) -> tuple[float, float]:
    gross = round((float(exit_px) - float(entry)) * int(quantity), 2)
    net = round(gross - float(charges), 2)
    return gross, net


def short_pnl(entry: float, exit_px: float, quantity: int, charges: float) -> tuple[float, float]:
    gross = round((float(entry) - float(exit_px)) * int(quantity), 2)
    net = round(gross - float(charges), 2)
    return gross, net


def performance_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [t for t in trades if t.get("net_pnl") is not None and t.get("status") != "open"]
    nets = [float(t.get("net_pnl") or 0) for t in closed]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    peak = 0.0
    equity = 0.0
    max_dd = 0.0
    for n in nets:
        equity += n
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "total_trades": len(closed),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100.0, 1) if closed else 0.0,
        "avg_profit": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "max_drawdown": round(max_dd, 2),
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else (round(gross_profit, 2) if gross_profit else 0.0),
        "net_pnl": round(sum(nets), 2),
        "gross_pnl": round(sum(float(t.get("gross_pnl") or t.get("net_pnl") or 0) for t in closed), 2),
    }


class PaperTradingEngine:
    def __init__(self, db: Session | None, user_id: int):
        self.db = db
        self.user_id = user_id

    def get_config(self) -> dict[str, float]:
        if self.db is None:
            return dict(DEFAULT_CONFIG)
        row = self.db.get(PaperTradingConfigRow, self.user_id)
        if row is None:
            return dict(DEFAULT_CONFIG)
        return {
            "starting_capital": float(row.starting_capital),
            "max_allocation_per_trade": float(row.max_allocation_per_trade),
            "max_daily_loss": float(row.max_daily_loss),
            "slippage_pct": float(row.slippage_pct),
            "brokerage_per_order": float(row.brokerage_per_order),
            "charge_pct": float(row.charge_pct),
        }

    def save_config(self, patch: dict[str, Any]) -> dict[str, float]:
        current = self.get_config()
        for key in DEFAULT_CONFIG:
            if key in patch and patch[key] is not None:
                current[key] = float(patch[key])
        if self.db is None:
            return current
        row = self.db.get(PaperTradingConfigRow, self.user_id)
        if row is None:
            row = PaperTradingConfigRow(user_id=self.user_id)
            self.db.add(row)
        row.starting_capital = current["starting_capital"]
        row.max_allocation_per_trade = current["max_allocation_per_trade"]
        row.max_daily_loss = current["max_daily_loss"]
        row.slippage_pct = current["slippage_pct"]
        row.brokerage_per_order = current["brokerage_per_order"]
        row.charge_pct = current["charge_pct"]
        self.db.commit()
        return current

    def available_capital(self, realized_net: float) -> float:
        cfg = self.get_config()
        return round(float(cfg["starting_capital"]) + float(realized_net), 2)

    def open_long(
        self,
        *,
        instrument: str,
        strategy_name: str,
        symbol: str,
        exchange: str,
        quantity: int,
        mark: float,
        stop_loss: float,
        target: float,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        fill = simulate_fill("BUY", mark, cfg["slippage_pct"])
        brok, exch = order_charges(
            quantity, fill, brokerage=cfg["brokerage_per_order"], charge_pct=cfg["charge_pct"]
        )
        order_id = f"PAPER-{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        logger.info(
            "PAPER entry instrument=%s symbol=%s qty=%s mark=%s fill=%s order=%s",
            instrument,
            symbol,
            quantity,
            mark,
            fill,
            order_id,
        )
        if self.db is not None:
            self.db.add(
                PaperOrder(
                    user_id=self.user_id,
                    paper_order_id=order_id,
                    strategy_name=strategy_name,
                    tradingsymbol=symbol,
                    instrument=instrument,
                    exchange=exchange,
                    transaction_type="BUY",
                    quantity=int(quantity),
                    entry_price=fill,
                    status="OPEN",
                    stop_loss=float(stop_loss or 0),
                    target=float(target or 0),
                    brokerage=brok,
                    exchange_charges=exch,
                    execution_ts=now,
                    detail_json=json.dumps({"mark": mark, "slippage_pct": cfg["slippage_pct"]}),
                )
            )
            self.db.commit()
        return {
            "ok": True,
            "order_id": order_id,
            "entry": fill,
            "fill_source": "paper_live_price",
            "charges": round(brok + exch, 2),
            "brokerage": brok,
            "exchange_charges": exch,
            "qty": int(quantity),
        }

    def close_long(
        self,
        *,
        order_id: str,
        instrument: str,
        strategy_name: str,
        symbol: str,
        quantity: int,
        entry: float,
        mark: float,
        entry_charges: float,
        reason: str,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        fill = simulate_fill("SELL", mark, cfg["slippage_pct"])
        brok, exch = order_charges(
            quantity, fill, brokerage=cfg["brokerage_per_order"], charge_pct=cfg["charge_pct"]
        )
        charges = round(float(entry_charges or 0) + brok + exch, 2)
        gross, net = long_pnl(entry, fill, quantity, charges)
        now = datetime.now(timezone.utc)
        logger.info(
            "PAPER exit instrument=%s symbol=%s qty=%s mark=%s fill=%s net=%s reason=%s",
            instrument,
            symbol,
            quantity,
            mark,
            fill,
            net,
            reason,
        )
        if self.db is not None:
            row = (
                self.db.query(PaperOrder)
                .filter(PaperOrder.user_id == self.user_id, PaperOrder.paper_order_id == order_id)
                .one_or_none()
            )
            if row is not None:
                row.status = "COMPLETED"
                row.exit_price = fill
                row.exit_reason = reason
                row.exit_ts = now
                row.gross_pnl = gross
                row.net_pnl = net
                row.brokerage = float(row.brokerage or 0) + brok
                row.exchange_charges = float(row.exchange_charges or 0) + exch
            self.db.add(
                PaperTrade(
                    user_id=self.user_id,
                    paper_order_id=order_id,
                    instrument=instrument,
                    strategy_name=strategy_name,
                    tradingsymbol=symbol,
                    side="BUY",
                    quantity=int(quantity),
                    entry_price=float(entry),
                    exit_price=fill,
                    gross_pnl=gross,
                    charges=charges,
                    net_pnl=net,
                    exit_reason=reason,
                    closed_at=now,
                )
            )
            self.db.commit()
        return {
            "ok": True,
            "exit": fill,
            "fill_source": "paper_live_price",
            "gross_pnl": gross,
            "charges": charges,
            "net_pnl": net,
            "brokerage": brok,
            "exchange_charges": exch,
        }

    def open_short(
        self,
        *,
        instrument: str,
        strategy_name: str,
        symbol: str,
        exchange: str,
        quantity: int,
        mark: float,
        stop_loss: float,
        target: float,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        fill = simulate_fill("SELL", mark, cfg["slippage_pct"])
        brok, exch = order_charges(
            quantity, fill, brokerage=cfg["brokerage_per_order"], charge_pct=cfg["charge_pct"]
        )
        order_id = f"PAPER-{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        logger.info(
            "PAPER short instrument=%s symbol=%s qty=%s mark=%s fill=%s order=%s",
            instrument,
            symbol,
            quantity,
            mark,
            fill,
            order_id,
        )
        if self.db is not None:
            self.db.add(
                PaperOrder(
                    user_id=self.user_id,
                    paper_order_id=order_id,
                    strategy_name=strategy_name,
                    tradingsymbol=symbol,
                    instrument=instrument,
                    exchange=exchange,
                    transaction_type="SELL",
                    quantity=int(quantity),
                    entry_price=fill,
                    status="OPEN",
                    stop_loss=float(stop_loss or 0),
                    target=float(target or 0),
                    brokerage=brok,
                    exchange_charges=exch,
                    execution_ts=now,
                    detail_json=json.dumps({"mark": mark, "slippage_pct": cfg["slippage_pct"]}),
                )
            )
            self.db.commit()
        return {
            "ok": True,
            "order_id": order_id,
            "entry": fill,
            "fill_source": "paper_live_price",
            "charges": round(brok + exch, 2),
            "brokerage": brok,
            "exchange_charges": exch,
            "qty": int(quantity),
        }

    def close_short(
        self,
        *,
        order_id: str,
        instrument: str,
        strategy_name: str,
        symbol: str,
        quantity: int,
        entry: float,
        mark: float,
        entry_charges: float,
        reason: str,
    ) -> dict[str, Any]:
        cfg = self.get_config()
        fill = simulate_fill("BUY", mark, cfg["slippage_pct"])
        brok, exch = order_charges(
            quantity, fill, brokerage=cfg["brokerage_per_order"], charge_pct=cfg["charge_pct"]
        )
        charges = round(float(entry_charges or 0) + brok + exch, 2)
        gross, net = short_pnl(entry, fill, quantity, charges)
        now = datetime.now(timezone.utc)
        logger.info(
            "PAPER cover instrument=%s symbol=%s qty=%s mark=%s fill=%s net=%s reason=%s",
            instrument,
            symbol,
            quantity,
            mark,
            fill,
            net,
            reason,
        )
        if self.db is not None:
            row = (
                self.db.query(PaperOrder)
                .filter(PaperOrder.user_id == self.user_id, PaperOrder.paper_order_id == order_id)
                .one_or_none()
            )
            if row is not None:
                row.status = "COMPLETED"
                row.exit_price = fill
                row.exit_reason = reason
                row.exit_ts = now
                row.gross_pnl = gross
                row.net_pnl = net
                row.brokerage = float(row.brokerage or 0) + brok
                row.exchange_charges = float(row.exchange_charges or 0) + exch
            self.db.add(
                PaperTrade(
                    user_id=self.user_id,
                    paper_order_id=order_id,
                    instrument=instrument,
                    strategy_name=strategy_name,
                    tradingsymbol=symbol,
                    side="SELL",
                    quantity=int(quantity),
                    entry_price=float(entry),
                    exit_price=fill,
                    gross_pnl=gross,
                    charges=charges,
                    net_pnl=net,
                    exit_reason=reason,
                    closed_at=now,
                )
            )
            self.db.commit()
        return {
            "ok": True,
            "exit": fill,
            "fill_source": "paper_live_price",
            "gross_pnl": gross,
            "charges": charges,
            "net_pnl": net,
            "brokerage": brok,
            "exchange_charges": exch,
        }


def paper_dashboard(redis_client, db: Session | None, user_id: int, mode: str) -> dict[str, Any]:
    """Open paper positions, today's history, and performance from the paper books."""
    engine = PaperTradingEngine(db, user_id)
    cfg = engine.get_config()
    positions: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    books: dict[str, Any] = {}
    realized = 0.0
    for instrument in SCALP_INSTRUMENTS:
        raw = redis_client.get(f"scalping:desk:{user_id}:{instrument}:paper")
        try:
            book = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            book = {}
        if not isinstance(book, dict):
            book = {}
        realized += float(book.get("paper_realized_pnl") or 0)
        active = list(book.get("active_trades") or [])
        closed = list(book.get("trade_history") or [])
        books[instrument] = {
            "daily_pnl": round(float(book.get("daily_pnl") or 0), 2),
            "trades_today": int(book.get("trades_today") or 0),
            "wins_today": int(book.get("wins_today") or 0),
            "open_positions": len(active),
        }
        for trade in active:
            if isinstance(trade, dict):
                positions.append({**trade, "instrument": instrument, "status": "open"})
        for trade in closed:
            if isinstance(trade, dict):
                history.append({**trade, "instrument": instrument, "status": "closed"})
    for desk, key in (
        ("intraday", f"intraday_desk:state:{user_id}:paper"),
        ("swing", f"swing_desk:state:{user_id}:paper"),
    ):
        raw = redis_client.get(key)
        try:
            book = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            book = {}
        if not isinstance(book, dict):
            book = {}
        realized += float(book.get("paper_realized_pnl") or 0)
        active = list(book.get("active_positions") or [])
        closed = list(book.get("trade_history") or [])
        books[desk] = {
            "daily_pnl": round(float(book.get("daily_pnl") or 0), 2),
            "trades_today": int(book.get("trades_today") or 0),
            "wins_today": int(book.get("wins_today") or 0),
            "open_positions": len(active),
        }
        for trade in active:
            if isinstance(trade, dict):
                positions.append({**trade, "instrument": desk, "status": "open"})
        for trade in closed:
            if isinstance(trade, dict):
                history.append({**trade, "instrument": desk, "status": "closed"})
    priced = []
    for trade in history:
        net = trade.get("net_pnl")
        if net is None:
            net = trade.get("pnl") if trade.get("pnl") is not None else trade.get("realized_pnl")
        priced.append({**trade, "net_pnl": net, "gross_pnl": trade.get("gross_pnl", net)})
    equity = []
    running = float(cfg["starting_capital"])
    for trade in priced:
        running = round(running + float(trade.get("net_pnl") or 0), 2)
        equity.append(
            {
                "label": str(trade.get("exit_time") or trade.get("closed_at") or trade.get("option_symbol") or ""),
                "equity": running,
                "net_pnl": float(trade.get("net_pnl") or 0),
            }
        )
    return {
        "mode": mode,
        "config": cfg,
        "starting_capital": cfg["starting_capital"],
        "capital": engine.available_capital(realized),
        "realized_pnl": round(realized, 2),
        "books": books,
        "positions": positions,
        "history": history[-100:],
        "equity_curve": equity[-100:],
        "performance": performance_stats(priced),
    }
