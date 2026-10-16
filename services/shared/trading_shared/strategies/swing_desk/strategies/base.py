"""Base swing strategy interface (long-only)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd


@dataclass
class SwingSignal:
    entry: float
    stoploss: float
    strategy_id: str = ""
    strategy_code: str = ""
    max_hold_days: int = 60
    trailing_pct: float | None = None
    use_chandelier: bool = False
    chandelier_atr_mult: float = 3.0


class SwingStrategy(ABC):
    id: str = ""
    code: str = ""
    max_hold_days: int = 60
    cooldown_bars: int = 0  # bars after exit before re-entry (0 = off)

    @abstractmethod
    def try_entry(self, df: pd.DataFrame, idx: int, in_position: bool) -> SwingSignal | None:
        """Return long entry signal on bar idx."""

    @abstractmethod
    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        """Return (exit_price, reason) if position should close."""

    def update_position(self, position: dict, row: pd.Series) -> None:
        from trading_shared.strategies.swing_desk.exits import update_trailing_layers

        update_trailing_layers(position, row)

    def _hold_days_exceeded(self, position: dict, idx: int) -> bool:
        entry_idx = int(position.get("entry_idx", idx))
        max_days = int(position.get("max_hold_days") or self.max_hold_days)
        return (idx - entry_idx) >= max_days

    def _stop_hit(self, position: dict, row: pd.Series) -> bool:
        return float(row["low"]) <= float(position["stoploss"])
