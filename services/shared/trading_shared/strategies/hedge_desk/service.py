"""Hedge desk cycle. Paper fills never import the live broker."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import redis

from trading_shared.execution.trading_mode import MODE_PAPER, TradingModeStore
from trading_shared.strategies.hedge_desk.chain import enrich_chain
from trading_shared.strategies.hedge_desk.constants import INSTRUMENTS, clamp_config, default_config
from trading_shared.strategies.hedge_desk.execution import execute_entry, execute_exit, paper_fill
from trading_shared.strategies.hedge_desk.payoff import combined_pnl, payoff_curve, structure_payoff
from trading_shared.strategies.hedge_desk.regime import detect_regime
from trading_shared.strategies.hedge_desk.risk import apply_risk_levels, entry_blockers, risk_budget, size_lots
from trading_shared.strategies.hedge_desk.selector import select_strategy
from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

IST = ZoneInfo("Asia/Kolkata")


def _empty_state() -> dict[str, Any]:
    return {
        "active": [],
        "history": [],
        "daily_pnl": 0.0,
        "realized_pnl": 0.0,
        "entries_today": 0,
        "trading_day": trading_day_key(),
        "last_regime": None,
    }


class HedgeDeskService:
    def __init__(self, db, user_id: int, instrument_key: str, redis_client=None):
        if instrument_key not in INSTRUMENTS:
            raise ValueError(f"Unknown instrument: {instrument_key}")
        self.db = db
        self.user_id = user_id
        self.instrument_key = instrument_key
        self.meta = INSTRUMENTS[instrument_key]
        self.redis = redis_client
        self._memory: dict[str, str] = {}

    def _mode(self) -> str:
        if self.redis is None:
            return MODE_PAPER
        from trading_shared.config import get_settings

        return TradingModeStore(get_settings().REDIS_URL).get(self.user_id)

    def _state_key(self, mode: str) -> str:
        return f"hedge:desk:{self.user_id}:{self.instrument_key}:{mode}"

    def _config_key(self) -> str:
        return f"hedge:config:{self.user_id}:{self.instrument_key}"

    def get_config(self) -> dict[str, Any]:
        key = self._config_key()
        raw = self.redis.get(key) if self.redis is not None else self._memory.get(key)
        loaded = json.loads(raw) if raw else None
        return clamp_config(loaded or default_config())

    def save_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = clamp_config({**self.get_config(), **(patch or {})})
        encoded = json.dumps(cfg)
        key = self._config_key()
        if self.redis is not None:
            self.redis.set(key, encoded)
        else:
            self._memory[key] = encoded
        return cfg

    def get_state(self, mode: str | None = None, now: datetime | None = None) -> dict[str, Any]:
        mode = mode or self._mode()
        key = self._state_key(mode)
        raw = self.redis.get(key) if self.redis is not None else self._memory.get(key)
        state = json.loads(raw) if raw else _empty_state()
        day = trading_day_key(now)
        if state.get("trading_day") != day:
            state["trading_day"] = day
            state["daily_pnl"] = 0.0
            state["entries_today"] = 0
        state.setdefault("active", [])
        state.setdefault("history", [])
        state["_mode"] = mode
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        mode = str(state.get("_mode") or self._mode())
        payload = {k: v for k, v in state.items() if not k.startswith("_")}
        key = self._state_key(mode)
        encoded = json.dumps(payload)
        if self.redis is not None:
            self.redis.setex(key, 86400 * 7, encoded)
        else:
            self._memory[key] = encoded

    def open_count(self, mode: str) -> int:
        total = 0
        if self.redis is None:
            return 0
        for instrument in INSTRUMENTS:
            raw = self.redis.get(f"hedge:desk:{self.user_id}:{instrument}:{mode}")
            if not raw:
                continue
            try:
                book = json.loads(raw)
            except json.JSONDecodeError:
                continue
            total += len(book.get("active") or [])
        return total

    def cycle(
        self,
        *,
        chain: dict[str, Any],
        features: dict[str, Any],
        stale: bool = False,
        manual_code: str | None = None,
        allow_entry: bool = True,
        quote_lots: int = 1,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if not self._acquire_cycle_lock():
            mode = self._mode()
            state = self.get_state(mode)
            return {
                "instrument": self.instrument_key,
                "mode": mode,
                "regime": state.get("last_regime"),
                "active": state.get("active") or [],
                "history": (state.get("history") or [])[-30:],
                "daily_pnl": state.get("daily_pnl"),
                "entered": None,
                "blocked": [],
                "proposal": None,
                "config": self.get_config(),
                "chain_rows": [],
                "spot": None,
                "vix": None,
            }
        try:
            return self._cycle_locked(
                chain=chain,
                features=features,
                stale=stale,
                manual_code=manual_code,
                allow_entry=allow_entry,
                quote_lots=quote_lots,
                now=now,
            )
        finally:
            self._release_cycle_lock()

    def _acquire_cycle_lock(self) -> bool:
        if self.redis is None:
            return True
        try:
            return bool(self.redis.set(self._lock_key(), "1", nx=True, ex=20))
        except TypeError:
            return True

    def _release_cycle_lock(self) -> None:
        if self.redis is None:
            return
        delete = getattr(self.redis, "delete", None)
        if delete is not None:
            delete(self._lock_key())

    def _lock_key(self) -> str:
        return f"hedge:cycle:{self.user_id}:{self.instrument_key}"

    def _cycle_locked(
        self,
        *,
        chain: dict[str, Any],
        features: dict[str, Any],
        stale: bool,
        manual_code: str | None,
        allow_entry: bool,
        quote_lots: int,
        now: datetime | None,
    ) -> dict[str, Any]:
        config = self.get_config()
        mode = self._mode()
        now = now or datetime.now(timezone.utc)
        state = self.get_state(mode, now=now)
        enriched = enrich_chain(chain, now=now, rate=float(config.get("risk_free_rate") or 0.06))
        regime = detect_regime(features, config)
        state["last_regime"] = {"regime": regime["regime"], "reason": regime.get("reason")}
        self._mark_positions(state, enriched)
        self._manage_exits(state, config, now)
        entered = None
        blocked: list[str] = []
        proposal = None
        if not state["active"]:
            proposal = self._quote(enriched, regime["regime"], lots=quote_lots)
        wants_entry = allow_entry and (manual_code or config.get("auto_enabled"))
        if wants_entry and not state["active"]:
            blocked = entry_blockers(
                config=config,
                state=state,
                open_count=self.open_count(mode),
                expiry_today=self._expiry_today(enriched, now),
                stale=stale,
                same_underlying_open=bool(state["active"]),
            )
            if not blocked:
                entered = self._try_entry(state, config, enriched, regime["regime"], manual_code, mode)
        self.save_state(state)
        return {
            "instrument": self.instrument_key,
            "mode": mode,
            "regime": state["last_regime"],
            "active": state["active"],
            "history": state["history"][-30:],
            "daily_pnl": state["daily_pnl"],
            "entered": entered,
            "blocked": blocked,
            "proposal": proposal,
            "config": config,
            "chain_rows": enriched["rows"][:24],
            "spot": enriched["spot"],
            "vix": enriched.get("vix"),
        }

    def quote_order(self, chain: dict[str, Any], features: dict[str, Any], lots: int, strategy: str | None = None) -> dict[str, Any]:
        config = self.get_config()
        enriched = enrich_chain(chain, rate=float(config.get("risk_free_rate") or 0.06))
        regime = detect_regime(features, config)
        quote = self._quote(enriched, regime["regime"], lots=lots, manual_code=strategy)
        return {"regime": {"regime": regime["regime"], "reason": regime.get("reason")}, "quote": quote, "config": config}

    def place_manual(
        self,
        chain: dict[str, Any],
        features: dict[str, Any],
        lots: int,
        strategy: str | None = None,
        stale: bool = False,
    ) -> dict[str, Any]:
        """Place the triggered structure at the requested lot size. Auto can stay off."""
        preview = self.cycle(chain=chain, features=features, stale=stale, allow_entry=False)
        if preview.get("active"):
            return {"ok": False, "reason": "A hedge is already open", "preview": preview}
        config = self.get_config()
        mode = self._mode()
        state = self.get_state(mode)
        regime = str((preview.get("regime") or {}).get("regime") or "")
        code = strategy or (preview.get("proposal") or {}).get("strategy")
        blocked = entry_blockers(
            config=config,
            state=state,
            open_count=self.open_count(mode),
            expiry_today=self._expiry_today(enrich_chain(chain), datetime.now(timezone.utc)),
            stale=stale,
            same_underlying_open=bool(state.get("active")),
        )
        if blocked:
            return {"ok": False, "reason": blocked[0], "blocked": blocked}
        entered = self._try_entry(
            state, config, enrich_chain(chain, rate=float(config.get("risk_free_rate") or 0.06)),
            regime, code, mode, manual_lots=max(int(lots or 1), 1),
        )
        self.save_state(state)
        return {**entered, "mode": mode, "active": state.get("active")}

    def _quote(self, chain: dict[str, Any], regime: str, *, lots: int, manual_code: str | None = None) -> dict[str, Any] | None:
        config = self.get_config()
        lots = max(int(lots or 1), 1)
        bias = "BULLISH" if regime == "STRONG_BULLISH" else "BEARISH"
        selected = select_strategy(
            regime=regime, chain=chain, config=config, lots=lots, manual_code=manual_code, bias=bias,
        )
        if not selected:
            return None
        selected = apply_risk_levels(selected, config)
        required = float(selected.get("max_loss") or 0)
        capital = float(config.get("virtual_capital") or 0)
        budget = risk_budget(config, 0)
        risk_pct = float(config.get("risk_per_strategy_pct") or 0.5) / 100.0
        capital_for_cap = round(required / risk_pct, 2) if risk_pct else required
        return {
            "strategy": selected.get("strategy"),
            "name": selected.get("name"),
            "lots": lots,
            "max_loss": selected.get("max_loss"),
            "max_profit": selected.get("max_profit"),
            "breakevens": selected.get("breakevens"),
            "required_amount": round(required, 2),
            "stop_pnl": selected.get("stop_pnl"),
            "target_pnl": selected.get("target_pnl"),
            "risk_budget": budget,
            "capital": capital,
            "capital_for_risk_cap": capital_for_cap,
            "can_place": required > 0 and required <= capital,
            "legs": [
                {"side": leg.get("side"), "symbol": leg.get("symbol"), "qty": leg.get("qty"), "ltp": leg.get("ltp")}
                for leg in selected.get("legs") or []
            ],
        }

    def _try_entry(self, state, config, chain, regime: str, manual_code: str | None, mode: str, manual_lots: int | None = None):
        bias = "BULLISH" if regime == "STRONG_BULLISH" else "BEARISH"
        if manual_lots:
            lots = max(int(manual_lots), 1)
            selected = select_strategy(
                regime=regime, chain=chain, config=config, lots=lots, manual_code=manual_code, bias=bias,
            )
            if not selected:
                return {"ok": False, "reason": "No eligible strategy"}
            selected = apply_risk_levels(selected, config)
            required = float(selected.get("max_loss") or 0)
            capital = float(config.get("virtual_capital") or 0)
            if required > capital:
                return {
                    "ok": False,
                    "reason": f"This order needs ₹{required:.0f}. Capital is ₹{capital:.0f}.",
                    "required_amount": round(required, 2),
                    "capital": capital,
                }
        else:
            selected = select_strategy(
                regime=regime, chain=chain, config=config, lots=1, manual_code=manual_code, bias=bias,
            )
            if not selected:
                return {"ok": False, "reason": "No eligible strategy"}
            lots = size_lots(selected, config, float(state.get("realized_pnl") or 0))
            if lots < 1:
                budget = risk_budget(config, float(state.get("realized_pnl") or 0))
                one = apply_risk_levels(selected, config)
                per_lot = float(one.get("max_loss") or 0)
                return {
                    "ok": False,
                    "reason": f"One lot needs ₹{per_lot:.0f}. Risk budget is ₹{budget:.0f}.",
                    "required_amount": round(per_lot, 2),
                }
            if lots != 1:
                selected = select_strategy(
                    regime=regime, chain=chain, config=config, lots=lots, manual_code=manual_code, bias=bias,
                )
            if not selected:
                return {"ok": False, "reason": "No eligible strategy"}
        selected = apply_risk_levels(selected, config)
        fill_fn = self._fill_fn(mode, config)
        result = execute_entry(selected, fill_fn=fill_fn, flatten_fn=fill_fn)
        if not result.get("ok"):
            return result
        parent = {
            "id": result["parent_id"],
            "strategy": selected["strategy"],
            "name": selected.get("name"),
            "instrument": self.instrument_key,
            "mode": mode,
            "status": "open",
            "legs": result["legs"],
            "max_loss": selected.get("max_loss"),
            "max_profit": selected.get("max_profit"),
            "breakevens": selected.get("breakevens"),
            "stop_pnl": selected.get("stop_pnl"),
            "target_pnl": selected.get("target_pnl"),
            "opened_at": (getattr(self, "_clock", None) or datetime.now(timezone.utc)).isoformat(),
            "peak_pnl": 0.0,
            "combined_pnl": 0.0,
            "profile": config.get("profile"),
        }
        parent["combined_pnl"] = combined_pnl(parent["legs"])
        parent["payoff_curve"] = payoff_curve(parent, _grid(chain.get("spot") or 0))
        state["active"] = [parent]
        state["entries_today"] = int(state.get("entries_today") or 0) + 1
        self._persist_open(parent, regime)
        return {"ok": True, "parent_id": parent["id"], "strategy": parent["strategy"]}

    def _fill_fn(self, mode: str, config: dict[str, Any]):
        if mode == MODE_PAPER:
            return lambda leg: paper_fill(leg, config)

        def _live(leg: dict[str, Any]) -> dict[str, Any]:
            from trading_shared.strategies.hedge_desk.live_broker import place_leg

            return place_leg(self.db, self.user_id, leg)

        return _live

    def _mark_positions(self, state: dict[str, Any], chain: dict[str, Any]) -> None:
        by_symbol = {str(row.get("symbol")): row for row in chain.get("rows") or []}
        future = chain.get("future") or {}
        for parent in state.get("active") or []:
            marks = {}
            for leg in parent.get("legs") or []:
                if str(leg.get("kind")) == "future":
                    mark = float(future.get("ltp") or leg.get("ltp") or leg.get("entry") or 0)
                else:
                    row = by_symbol.get(str(leg.get("symbol")))
                    mark = float((row or {}).get("ltp") or leg.get("ltp") or leg.get("entry") or 0)
                leg["ltp"] = mark
                marks[str(leg.get("leg_id") or leg.get("symbol"))] = mark
            parent["combined_pnl"] = combined_pnl(parent["legs"], marks)
            parent["peak_pnl"] = max(float(parent.get("peak_pnl") or 0), float(parent["combined_pnl"]))

    def _manage_exits(self, state: dict[str, Any], config: dict[str, Any], now: datetime) -> None:
        kept = []
        for parent in list(state.get("active") or []):
            reason = self._exit_reason(parent, config, now)
            if not reason:
                kept.append(parent)
                continue
            if not self._close_parent(state, parent, config, reason, now):
                kept.append(parent)
        state["active"] = kept

    def emergency_exit(self, chain: dict[str, Any] | None = None) -> dict[str, Any]:
        """Close the open hedge now. Stop and target are not required."""
        if not self._acquire_cycle_lock():
            return {"ok": False, "reason": "Exit already in progress"}
        try:
            config = self.get_config()
            mode = self._mode()
            state = self.get_state(mode)
            if chain:
                self._mark_positions(state, enrich_chain(chain, rate=float(config.get("risk_free_rate") or 0.06)))
            if not state.get("active"):
                return {"ok": False, "reason": "No open hedge"}
            parent = state["active"][0]
            closed = self._close_parent(state, parent, config, "emergency", datetime.now(timezone.utc))
            if closed:
                state["active"] = [item for item in state["active"] if item.get("id") != parent.get("id")]
            self.save_state(state)
            if not closed:
                return {"ok": False, "reason": parent.get("exit_pending") or "Exit was not filled", "active": state.get("active")}
            return {"ok": True, "exit_reason": "emergency", "active": state.get("active"), "pnl": parent.get("combined_pnl")}
        finally:
            self._release_cycle_lock()

    def _close_parent(self, state: dict[str, Any], parent: dict[str, Any], config: dict[str, Any], reason: str, now: datetime) -> bool:
        mode = str(parent.get("mode") or state.get("_mode") or MODE_PAPER)
        result = execute_exit(parent["legs"], fill_fn=self._fill_fn(mode, config))
        if not result.get("ok"):
            parent["exit_pending"] = result.get("reason") or reason
            return False
        for closed in result["legs"]:
            match = next((leg for leg in parent["legs"] if leg.get("leg_id") == closed.get("leg_id")), None)
            if match is not None:
                match["ltp"] = closed.get("exit")
                match["status"] = "closed"
        pnl = combined_pnl(parent["legs"])
        parent["status"] = "closed"
        parent["combined_pnl"] = pnl
        parent["exit_reason"] = reason
        parent["closed_at"] = now.isoformat()
        state["history"] = (state.get("history") or [])[-99:] + [parent]
        state["daily_pnl"] = round(float(state.get("daily_pnl") or 0) + pnl, 2)
        state["realized_pnl"] = round(float(state.get("realized_pnl") or 0) + pnl, 2)
        self._persist_close(parent, pnl, reason)
        return True

    def _exit_reason(self, parent: dict[str, Any], config: dict[str, Any], now: datetime) -> str | None:
        pnl = float(parent.get("combined_pnl") or 0)
        stop = float(parent.get("stop_pnl") or 0)
        target = float(parent.get("target_pnl") or 0)
        if stop and pnl <= stop:
            return "stop"
        if target and pnl >= target:
            return "target"
        unit = abs(stop) or 1.0
        peak = float(parent.get("peak_pnl") or 0)
        if peak >= unit * float(config.get("trail_arm_r") or 1) and pnl <= peak - unit * float(config.get("trail_giveback_r") or 0.4):
            return "trail"
        opened = parent.get("opened_at")
        profile = str(parent.get("profile") or config.get("profile") or "intraday")
        limit = float(config["scalp_max_hold_minutes"] if profile == "scalping" else config["intraday_max_hold_minutes"])
        if opened:
            try:
                start = datetime.fromisoformat(str(opened))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                if now - start >= timedelta(minutes=limit):
                    return "time"
            except ValueError:
                return None
        return None

    def _expiry_today(self, chain: dict[str, Any], now: datetime) -> bool:
        text = str(chain.get("expiry") or "")
        if not text:
            return False
        today = now.astimezone(IST).date().isoformat()
        return text[:10] == today

    def _persist_open(self, parent: dict[str, Any], regime: str) -> None:
        self._write_rows(parent, regime, closed=False)

    def _persist_close(self, parent: dict[str, Any], pnl: float, reason: str) -> None:
        self._write_rows(parent, "", closed=True, pnl=pnl, reason=reason)

    def _write_rows(self, parent: dict[str, Any], regime: str, *, closed: bool, pnl: float = 0, reason: str = "") -> None:
        if self.db is None:
            return
        try:
            from trading_shared.models.hedge import (
                HedgeDailySummary,
                HedgeExecution,
                HedgeOrderLeg,
                HedgePnl,
                HedgePosition,
                HedgeSignal,
                HedgeTrade,
            )

            payload = json.dumps(parent, default=str)
            if not closed:
                self.db.add(HedgeSignal(user_id=self.user_id, instrument=self.instrument_key, strategy=parent["strategy"], regime=regime, detail_json=payload))
                self.db.add(HedgeExecution(user_id=self.user_id, parent_id=parent["id"], instrument=self.instrument_key, strategy=parent["strategy"], mode=parent["mode"], status="open", detail_json=payload))
                self.db.add(HedgePosition(user_id=self.user_id, parent_id=parent["id"], instrument=self.instrument_key, mode=parent["mode"], status="open", detail_json=payload))
                for leg in parent.get("legs") or []:
                    self.db.add(HedgeOrderLeg(parent_id=parent["id"], leg_id=str(leg.get("leg_id")), symbol=str(leg.get("symbol") or ""), side=str(leg.get("side") or ""), qty=int(leg.get("qty") or 0), price=float(leg.get("entry") or 0), status="filled"))
            else:
                self.db.add(HedgeTrade(user_id=self.user_id, parent_id=parent["id"], instrument=self.instrument_key, strategy=parent.get("strategy") or "", mode=parent.get("mode") or "paper", net_pnl=pnl, exit_reason=reason, detail_json=payload))
                self.db.add(HedgePnl(user_id=self.user_id, parent_id=parent["id"], net_pnl=pnl, max_profit=parent.get("max_profit"), max_loss=parent.get("max_loss")))
                self.db.add(HedgeDailySummary(user_id=self.user_id, instrument=self.instrument_key, trading_day=trading_day_key(), mode=parent.get("mode") or "paper", net_pnl=pnl, trades=1))
            self.db.commit()
        except Exception:
            try:
                self.db.rollback()
            except Exception:
                pass

    def snapshot(self, chain: dict[str, Any] | None = None, features: dict[str, Any] | None = None) -> dict[str, Any]:
        mode = self._mode() if self.redis is not None else MODE_PAPER
        state = self.get_state(mode)
        preview = None
        if chain:
            enriched = enrich_chain(chain)
            if features:
                regime = detect_regime(features, self.get_config())
                preview = {"regime": regime["regime"], "reason": regime.get("reason")}
            curve = []
            if state["active"]:
                curve = state["active"][0].get("payoff_curve") or []
            return {
                "instrument": self.instrument_key,
                "label": self.meta["label"],
                "mode": mode,
                "config": self.get_config(),
                "active": state["active"],
                "history": state["history"][-30:],
                "daily_pnl": state["daily_pnl"],
                "regime": state.get("last_regime") or preview,
                "chain_rows": enriched["rows"][:24],
                "spot": enriched["spot"],
                "payoff": curve,
                "performance": _performance(state["history"]),
            }
        return {
            "instrument": self.instrument_key,
            "label": self.meta["label"],
            "mode": mode,
            "config": self.get_config(),
            "active": state["active"],
            "history": state["history"][-30:],
            "daily_pnl": state["daily_pnl"],
            "regime": state.get("last_regime"),
            "performance": _performance(state["history"]),
        }


def _grid(spot: float) -> list[float]:
    if spot <= 0:
        return []
    return [round(spot * (1 + step), 2) for step in (-0.04, -0.02, -0.01, 0, 0.01, 0.02, 0.04)]


def _performance(history: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [float(row.get("combined_pnl") or 0) for row in history]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    by_strategy: dict[str, float] = {}
    for row in history:
        code = str(row.get("strategy") or "")
        by_strategy[code] = round(by_strategy.get(code, 0.0) + float(row.get("combined_pnl") or 0), 2)
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "trades": len(nets),
        "win_rate": round(len(wins) / len(nets) * 100, 1) if nets else 0,
        "net_pnl": round(sum(nets), 2),
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else 0,
        "by_strategy": by_strategy,
    }


def margin_view(structure: dict[str, Any]) -> dict[str, Any]:
    payoff = structure_payoff(structure)
    return {"required_margin": payoff.get("max_loss"), "max_profit": payoff.get("max_profit"), "breakevens": payoff.get("breakevens")}
