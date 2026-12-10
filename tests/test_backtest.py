"""v2 回測與股息日曆的測試：純函數測試，不連網、不跑 Streamlit。

跑法（在本機或 CI 手動執行）：python -m pytest tests/ -v
本任務因安全限制沒有在本機執行過這些測試，合併前請務必先跑一次。
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.backtest_v2 import BacktestConfig, run_backtest_v2  # noqa: E402
from src.data import compute_kd  # noqa: E402
from src.dividends import dividend_calendar  # noqa: E402


def _flat_series(n=100, price=20.0):
    dates = [f"2024-01-{i + 1:02d}" if i < 28 else f"2024-02-{i - 27:02d}" for i in range(n)]
    closes = [price] * n
    k_values = [50.0] * n
    d_values = [50.0] * n
    dividends = [False] * n
    return dates, closes, k_values, d_values, dividends


def test_no_trade_when_no_signal():
    """價格、K、D 都不動時不應有任何交易，報酬應為 0。"""
    dates, closes, ks, ds, divs = _flat_series()
    result = run_backtest_v2(dates, closes, ks, ds, divs)
    assert result["total_trades"] == 0
    assert result["total_return_pct"] == 0.0
    assert result["win_rate_pct"] == 0.0
    assert len(result["equity_curve"]) == len(dates)


def test_costs_make_a_round_trip_worse_than_gross():
    """同一筆交易，扣成本後的報酬應低於未扣成本的報酬。"""
    dates, closes, ks, ds, divs = _flat_series(n=30, price=20.0)
    # 第 5 天除息，第 6~10 天 K、D 低於 35，第 11 天 K 穿越 D 買進，
    # 之後 K、D 衝到 90 以上鈍化，第 16 天 K 跌回 82 以下賣出。
    divs[5] = True
    for i in range(6, 11):
        ks[i] = 20.0
        ds[i] = 20.0
    ks[11] = 40.0
    ds[11] = 30.0
    for i in range(12, 16):
        ks[i] = 90.0
        ds[i] = 90.0
    ks[16] = 70.0
    ds[16] = 85.0
    closes[16] = 22.0  # 賣出價高於買進價 20 元
    cfg = BacktestConfig(buy_kd=35, hold_days=4)
    result = run_backtest_v2(dates, closes, ks, ds, divs, cfg)
    assert result["total_trades"] >= 1
    trade = result["trades"][0]
    assert trade["return_pct"] < trade["gross_return_pct"]
    assert trade["gross_return_pct"] == 10.0  # (22 - 20) / 20


def test_max_drawdown_and_buy_and_hold_reported():
    """下跌行情應出現負的最大回撤，且買進持有對照組有數字。"""
    dates, closes, ks, ds, divs = _flat_series(n=40, price=20.0)
    for i in range(20, 40):
        closes[i] = 20.0 - (i - 19) * 0.5  # 一路跌到 10 元
    result = run_backtest_v2(dates, closes, ks, ds, divs)
    # 策略本身沒有進場時權益不動、回撤為 0；買進持有對照組才會反映下跌
    assert result["max_drawdown_pct"] == 0.0
    assert result["buy_and_hold_max_drawdown_pct"] < 0
    assert result["buy_and_hold_return_pct"] < 0
    assert result["in_sample"]["total_trades"] + result["out_sample"]["total_trades"] >= 0
    assert result["split_date"]  # 切分日應有值


def test_compute_kd_stays_in_range():
    """K、D 應落在 0~100 之間，且長度與輸入一致。"""
    closes = [20.0 + i * 0.1 for i in range(30)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    ks, ds = compute_kd(closes, highs, lows)
    assert len(ks) == len(closes) == len(ds)
    assert all(0.0 <= v <= 100.0 for v in ks)
    assert all(0.0 <= v <= 100.0 for v in ds)


def test_dividend_calendar():
    """股息日曆：最近一次除息日、天數、最近 12 個月總額都要算對。"""
    result = dividend_calendar(
        ["2025-06-16", "2025-09-16", "2025-12-16", "2026-03-16"],
        [0.10, 0.11, 0.12, 0.13],
        today="2026-03-20",
    )
    assert result["last_dividend_date"] == "2026-03-16"
    assert result["days_since_last_dividend"] == 4
    assert result["dividend_count"] == 4
    assert result["recent_dividends"][0]["date"] == "2026-03-16"
    assert result["total_dividends_12m"] == 0.46


def test_dividend_calendar_empty():
    """沒有配息紀錄時不應拋錯，應回傳 None / 空清單。"""
    result = dividend_calendar([], [], today="2026-03-20")
    assert result["last_dividend_date"] is None
    assert result["days_since_last_dividend"] is None
    assert result["recent_dividends"] == []
