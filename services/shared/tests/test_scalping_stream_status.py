from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from trading_shared.strategies.scalping_desk.service import ScalpingDeskService


class _StubService:
    settings = type("S", (), {"SCALPING_STREAM_INTERVAL_SEC": 1.0})()

    def _age_seconds(self, iso):
        return ScalpingDeskService._age_seconds(self, iso)

    def _evals_per_minute(self, state):
        return ScalpingDeskService._evals_per_minute(self, state)


def test_evals_per_minute_counts_recent_history():
    svc = _StubService()
    now = datetime.now(timezone.utc)
    state = {
        "stream_eval_history": [
            (now - timedelta(seconds=10)).isoformat(),
            (now - timedelta(seconds=20)).isoformat(),
            (now - timedelta(seconds=70)).isoformat(),
        ]
    }
    assert svc._evals_per_minute(state) == 2


def test_record_stream_eval_trims_old_entries():
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    now = datetime.now(timezone.utc)
    state = {
        "stream_eval_history": [(now - timedelta(seconds=130)).isoformat()],
    }
    ScalpingDeskService._record_stream_eval(svc, state)
    assert len(state["stream_eval_history"]) == 1
    assert state["last_stream_eval_at"] == state["stream_eval_history"][0]


def test_mark_stream_eval_started_sets_started_at():
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    state = {}
    ScalpingDeskService._mark_stream_eval_started(svc, state)
    assert state.get("last_stream_eval_started_at")
    started = datetime.fromisoformat(state["last_stream_eval_started_at"])
    assert started.tzinfo is not None


def test_newer_iso_prefers_later_timestamp():
    older = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    newer = datetime.now(timezone.utc).isoformat()
    assert ScalpingDeskService._newer_iso(older, newer) == newer
    assert ScalpingDeskService._newer_iso(newer, older) == newer
    assert ScalpingDeskService._newer_iso(None, older) == older
    assert ScalpingDeskService._newer_iso(None, None) is None


def test_build_stream_status_uses_started_at_for_stall_when_completion_stale():
    """In-progress Angel-blocked cycles must not look stalled if start was recent."""
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    svc.settings = SimpleNamespace(SCALPING_STREAM_INTERVAL_SEC=1.0)
    svc.instrument_key = "nifty50"
    svc.meta = {"underlying": "NIFTY"}
    svc.bus = MagicMock()
    svc.bus.get_stream_status.return_value = {
        "connected": True,
        "last_tick_at": datetime.now(timezone.utc).isoformat(),
        "ticks_received": 10,
    }
    svc.bus.get_tick.return_value = {"ltp": 24000}
    svc.scrip = MagicMock()
    svc.scrip.index_token.return_value = SimpleNamespace(token="99926000")
    svc._read_stream_worker_heartbeat = MagicMock(
        return_value={
            "at": datetime.now(timezone.utc).isoformat(),
            "market_session": True,
            "enabled_desks": 1,
        }
    )

    now = datetime.now(timezone.utc)
    state = {
        "stream_connected": True,
        # Last completion is older than the 20s stall threshold...
        "last_stream_eval_at": (now - timedelta(seconds=25)).isoformat(),
        # ...but this cycle started recently (blocked on Angel).
        "last_stream_eval_started_at": (now - timedelta(seconds=3)).isoformat(),
        "stream_eval_history": [(now - timedelta(seconds=25)).isoformat()],
    }
    config = {"auto_trading_enabled": True}

    status = ScalpingDeskService._build_stream_status(svc, state, config)
    assert status["stream_worker_phase"] == "running"
    assert status["stream_worker_active"] is True
    assert status["eval_age_sec"] is not None and status["eval_age_sec"] <= 5
    assert status["eval_completion_age_sec"] is not None and status["eval_completion_age_sec"] >= 20
    assert status["last_stream_eval_started_at"] == state["last_stream_eval_started_at"]
    assert status["last_stream_eval_activity_at"] == state["last_stream_eval_started_at"]


def test_build_stream_status_stalled_when_no_activity():
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    svc.settings = SimpleNamespace(SCALPING_STREAM_INTERVAL_SEC=1.0)
    svc.instrument_key = "nifty50"
    svc.meta = {"underlying": "NIFTY"}
    svc.bus = MagicMock()
    svc.bus.get_stream_status.return_value = {
        "connected": True,
        "last_tick_at": datetime.now(timezone.utc).isoformat(),
        "ticks_received": 10,
    }
    svc.bus.get_tick.return_value = {"ltp": 24000}
    svc.scrip = MagicMock()
    svc.scrip.index_token.return_value = SimpleNamespace(token="99926000")
    svc._read_stream_worker_heartbeat = MagicMock(
        return_value={
            "at": datetime.now(timezone.utc).isoformat(),
            "market_session": True,
            "enabled_desks": 1,
        }
    )

    now = datetime.now(timezone.utc)
    state = {
        "stream_connected": True,
        "last_stream_eval_at": (now - timedelta(seconds=45)).isoformat(),
        "last_stream_eval_started_at": (now - timedelta(seconds=40)).isoformat(),
        "stream_eval_history": [],
    }
    config = {"auto_trading_enabled": True}

    status = ScalpingDeskService._build_stream_status(svc, state, config)
    assert status["stream_worker_phase"] == "stalled"
    assert status["stream_worker_active"] is False


def test_record_live_entry_result_persists_failure_state():
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    state = {}
    signal = {
        "timestamp": "2026-08-19T03:46:00+00:00",
        "signal_type": "PUT",
        "strategy_id": "smc_orb_fvg",
        "option_symbol": "NIFTY28AUG24250PE",
        "option_token": "12345",
        "entry": 18.5,
        "lots": 2,
    }

    result = ScalpingDeskService._record_live_entry_result(
        svc,
        state,
        signal,
        {"ok": False, "reason": ["Entry cooldown after a failed or recent live order"]},
        strategy_code="SCALP-SMC-003",
    )

    assert result["ok"] is False
    assert signal["trade_entry"]["strategy_code"] == "SCALP-SMC-003"
    assert state["last_live_entry_attempt"]["signal_type"] == "PUT"
    assert state["last_live_entry_failure"]["reason"] == ["Entry cooldown after a failed or recent live order"]


def test_record_live_entry_result_clears_failure_on_success():
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    state = {"last_live_entry_failure": {"reason": ["older failure"]}}
    signal = {
        "timestamp": "2026-08-19T03:47:00+00:00",
        "signal_type": "CALL",
        "strategy_id": "smc_orb_fvg",
    }

    result = ScalpingDeskService._record_live_entry_result(
        svc,
        state,
        signal,
        {"ok": True, "order_id": "OID-1"},
        strategy_code="SCALP-SMC-003",
    )

    assert result["ok"] is True
    assert signal["trade_entry"]["order_id"] == "OID-1"
    assert state["last_live_entry_failure"] is None
