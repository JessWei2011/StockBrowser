import asyncio
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

from backend.app.services.shioaji_adapter import (
    PriorityBrokerScheduler,
    ShioajiAdapter,
    format_index_amount,
    parse_kbars_to_1d_and_60m,
)


def _utc_ns(y: int, m: int, d: int, hh: int, mm: int, ss: int = 0) -> int:
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=timezone.utc).timestamp() * 1e9)


def test_parse_kbars_to_1d_and_60m_clamping_and_fixing_exclusion():
    # Simulate Shioaji 1m right-labeled UTC wall-clock bars
    kbars = SimpleNamespace(
        ts=[
            _utc_ns(2026, 12, 3, 8, 59, 0),   # pre-open trial -> discard
            _utc_ns(2026, 12, 3, 9, 0, 0),    # exact 09:00:00 -> 09:00 (not 08:00)
            _utc_ns(2026, 12, 3, 9, 1, 0),    # 09:01:00 -> 09:00
            _utc_ns(2026, 12, 3, 10, 0, 0),   # 10:00:00 -> 09:00
            _utc_ns(2026, 12, 3, 10, 1, 0),   # 10:01:00 -> 10:00
            _utc_ns(2026, 12, 3, 13, 30, 0),  # 13:30:00 -> 13:00
            _utc_ns(2026, 12, 3, 13, 33, 0),  # 13:33:00 delayed close -> 13:00
            _utc_ns(2026, 12, 3, 14, 30, 0),  # 14:30:00 Fixing -> excluded from 60m, included in 1D
        ],
        Open=[100, 101, 102, 103, 104, 105, 106, 106],
        High=[100, 102, 103, 104, 105, 106, 107, 106],
        Low=[100, 101, 101, 102, 103, 104, 105, 106],
        Close=[100, 102, 103, 104, 105, 106, 107, 106],
        Volume=[999, 10, 20, 30, 40, 50, 60, 500],
        Amount=[0, 0, 0, 0, 0, 0, 0, 0],
    )

    daily, hourly = parse_kbars_to_1d_and_60m(kbars, is_index=False)
    assert len(daily) == 1
    assert daily[0]["bar_date"] == "2026-12-03"
    assert daily[0]["open"] == 101.0  # 08:59 discarded
    assert daily[0]["close"] == 106.0
    assert daily[0]["volume"] == 710.0  # 10+20+30+40+50+60+500

    assert [h["bar_ts"] for h in hourly] == [
        "2026-12-03 09:00",
        "2026-12-03 10:00",
        "2026-12-03 13:00",
    ]
    assert hourly[0]["volume"] == 60.0   # 10 + 20 + 30
    assert hourly[1]["volume"] == 40.0
    assert hourly[2]["volume"] == 110.0  # 50 + 60 (14:30 Fixing 500 excluded!)


def test_format_index_amount_deterministic_under_100yi():
    # Early morning / OTC < 100億 (e.g., 50億 = 5_000_000_000 yuan) must NOT be mis-scaled
    val, text = format_index_amount(5_000_000_000.0, unit="yuan")
    assert val == 50.0
    assert text == "50億"

    val2, text2 = format_index_amount(759_234_535_180.0, unit="yuan")
    assert val2 == 7592.35
    assert text2 == "7,592億"


def test_priority_broker_scheduler_p0_preempts_p3_across_threads():
    sched = PriorityBrokerScheduler()
    order: list[str] = []
    gate = threading.Event()

    try:
        # Hold the single worker thread briefly while queuing P3 then P0
        f_hold = sched.submit(lambda: (gate.wait(timeout=2.0), order.append("hold")), priority=0)
        f_p3_a = sched.submit(lambda: order.append("p3_a"), priority=3)
        f_p3_b = sched.submit(lambda: order.append("p3_b"), priority=3)
        f_p0 = sched.submit(lambda: order.append("p0"), priority=0)

        assert sched.has_high_priority_pending()
        gate.set()
        for f in (f_hold, f_p3_a, f_p3_b, f_p0):
            f.result(timeout=5.0)

        assert order == ["hold", "p0", "p3_a", "p3_b"]

        # Verify async_submit across multiple fresh asyncio event loops
        async def _ping():
            return await sched.async_submit(lambda: "ok", priority=0)

        assert asyncio.run(_ping()) == "ok"
        assert asyncio.run(_ping()) == "ok"
    finally:
        sched.stop()


def test_adapter_stop_runs_logout_in_broker_thread():
    adapter = ShioajiAdapter()
    logout_threads: list[str] = []

    class DummyApi:
        def logout(self):
            logout_threads.append(threading.current_thread().name)

    adapter.api = DummyApi()
    adapter.is_logged_in = True
    adapter.is_connected = True
    adapter.stop()

    assert logout_threads == ["shioaji_broker_priority"]
    assert not adapter.is_logged_in
    assert not adapter.is_connected
