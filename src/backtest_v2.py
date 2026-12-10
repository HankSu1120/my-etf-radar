"""v2 回測模組：純函數、可測試、不連網、不依賴 Streamlit。

設計目標
----------
* 與原本 app.py 的「除息後低檔撈底 + 高檔鈍化抱緊」策略邏輯一致，
  但抽成純函數，方便寫測試、方便在不同區間重跑。
* 回測結果不再只有總報酬 / 勝率，補上交易成本、最大回撤、
  年化報酬、夏普值、買進持有對照組，以及樣本內 / 樣本外切分，
  避免只看全樣本的最漂亮數字就下結論。

交易成本預設值（台股 ETF 常見值，可調，不代表每家券商的實際費率）
------------------------------------------------------------------------
* 買進手續費率 buy_fee_rate = 0.001425（0.1425%）
* 賣出手續費率 sell_fee_rate = 0.001425（0.1425%）
* 賣出證交稅率 sell_tax_rate = 0.001（ETF 為 0.1%，個股為 0.3%，
  若改測個股請自行把 sell_tax_rate 改成 0.003）
* 以上費率只是預設值，請依自己的券商費率調整；回測結果不保證未來獲利。

輸入格式
--------
所有序列都用 plain list，不用 pandas / DataFrame，測試時可以直接
傳手寫的小數字，不用連網抓資料：
* dates: list[str]，例如 "2024-01-02"
* closes: list[float]，收盤價
* k_values / d_values: list[float]，KD 值
* dividend_flags: list[bool]，當天是否為除息日（True 代表當天有配息）
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class BacktestConfig:
    """回測設定，全部可調，預設值見模組 docstring。"""

    buy_kd: float = 35.0
    hold_days: int = 4
    # 除息後幾天內才算撈底窗口（與原本策略一致：20 天）
    div_window_days: int = 20
    # 高檔鈍化門檻（與原本策略一致：K、D 都 > 82）
    overbought_level: float = 82.0
    buy_fee_rate: float = 0.001425
    sell_fee_rate: float = 0.001425
    sell_tax_rate: float = 0.001  # ETF 0.1%；個股請改 0.003
    initial_capital: float = 1_000_000.0
    # 樣本內 / 樣本外切分：前 70% 為樣本內，後 30% 為樣本外
    in_sample_fraction: float = 0.7
    risk_free_rate_annual: float = 0.0
    trading_days_per_year: int = 252


@dataclass
class Trade:
    buy_date: str
    buy_price: float
    sell_date: str
    sell_price: float
    return_pct: float  # 扣成本後的單筆報酬（%）
    gross_return_pct: float = 0.0  # 未扣成本的單筆報酬（%）


def _max_drawdown(equity_curve: list[float]) -> float:
    """最大回撤（%），以權益曲線的高點回落幅度計算。"""
    peak = -math.inf
    worst = 0.0
    for value in equity_curve:
        if value > peak:
            peak = value
        if peak > 0:
            drawdown = (value - peak) / peak * 100.0
            if drawdown < worst:
                worst = drawdown
    return worst  # 負數或 0，例如 -12.34 代表最多從高點回落 12.34%


def _annualized_return(total_return_pct: float, n_days: int,
                       trading_days_per_year: int = 252) -> float:
    """把一段期間的總報酬換算成年化報酬（%），n_days 太短時回傳 0。"""
    if n_days <= 0 or total_return_pct <= -100.0:
        return 0.0
    years = n_days / trading_days_per_year
    if years <= 0:
        return 0.0
    return ((1.0 + total_return_pct / 100.0) ** (1.0 / years) - 1.0) * 100.0


def _sharpe_ratio(daily_returns_pct: list[float],
                  risk_free_rate_annual: float = 0.0,
                  trading_days_per_year: int = 252) -> float:
    """年化夏普值。樣本數不足或波動為 0 時回傳 0，不拋錯。"""
    if len(daily_returns_pct) < 2:
        return 0.0
    mean = sum(daily_returns_pct) / len(daily_returns_pct)
    variance = sum((r - mean) ** 2 for r in daily_returns_pct) / (len(daily_returns_pct) - 1)
    std = math.sqrt(variance)
    if std == 0:
        return 0.0
    daily_rf = risk_free_rate_annual / trading_days_per_year * 100.0
    return (mean - daily_rf) / std * math.sqrt(trading_days_per_year)


def _summarise_segment(trades: list[Trade], equity_start: float,
                       equity_end: float, n_days: int,
                       config: BacktestConfig) -> dict:
    """把一段區間（樣本內 / 樣本外）的交易整理成報酬、勝率等指標。"""
    total_return = 0.0
    if equity_start > 0:
        total_return = (equity_end - equity_start) / equity_start * 100.0
    wins = [t for t in trades if t.return_pct > 0]
    losses = [t for t in trades if t.return_pct <= 0]
    return {
        "total_return_pct": round(total_return, 2),
        "annualized_return_pct": round(
            _annualized_return(total_return, n_days, config.trading_days_per_year), 2),
        "total_trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 1) if trades else 0.0,
        "avg_win_pct": round(sum(t.return_pct for t in wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_pct": round(sum(t.return_pct for t in losses) / len(losses), 2) if losses else 0.0,
    }


def run_backtest_v2(dates, closes, k_values, d_values, dividend_flags,
                    config: BacktestConfig | None = None) -> dict:
    """跑一次 KD 撈底策略回測（純函數）。

    策略（與原本 app.py 一致）：
    * 空手時：除息後 div_window_days 天內、最近 5 天內 K 與 D 都曾
      低於 buy_kd，且當天 K 由下往上穿越 D，就買進。
    * 持有時：最近 hold_days 天 K 與 D 都 > 82，且當天 K 跌回 82
      以下，就賣出。
    * 期末仍持有：以最後一天收盤價結算（未平倉）。

    回傳 dict，包含總報酬、年化報酬、最大回撤、夏普值、買進持有
    對照組、樣本內 / 樣本外分段結果、權益曲線與逐筆交易。
    """
    cfg = config or BacktestConfig()
    n = len(closes)
    if n == 0 or not (len(dates) == len(k_values) == len(d_values)
                      == len(dividend_flags) == n):
        raise ValueError("dates / closes / k_values / d_values / dividend_flags 長度必須一致且不為空")

    # 最後一次除息日是第幾天（用索引記，O(n) 一次掃完，不用每筆往回找）
    last_div_index: list[int] = []
    last = -10 ** 9
    for i, flag in enumerate(dividend_flags):
        if flag:
            last = i
        last_div_index.append(last)

    # 權益曲線用「全數資金投入」比率法計算，不用 1 單位換算，
    # 避免現金與持倉市值重複計算：
    # * 空手：權益不變；* 持有：權益跟著收盤價漲跌；
    # * 買進當天先扣買進手續費；* 賣出當天再扣賣出手續費與證交稅。
    equity_curve: list[float] = []
    daily_returns_pct: list[float] = []
    trades: list[Trade] = []
    prev_equity = cfg.initial_capital

    # 回測狀態初始化（必須在迴圈前，否則第一次進場/結算會用到未定義的變數）
    position = 0
    buy_price = 0.0
    buy_date = ""
    buy_cost_per_unit = 0.0

    for i in range(n):
        close = closes[i]
        bought_today = False
        sold_today = False
        if position == 0:
            div_days = i - last_div_index[i]
            if div_days <= cfg.div_window_days and i >= 1:
                low_zone = any(
                    k_values[j] < cfg.buy_kd and d_values[j] < cfg.buy_kd
                    for j in range(max(0, i - 4), i + 1)
                )
                if low_zone and k_values[i] > d_values[i] and k_values[i - 1] <= d_values[i - 1]:
                    position = 1
                    buy_price = close
                    buy_date = dates[i]
                    buy_cost_per_unit = close * (1.0 + cfg.buy_fee_rate)
                    bought_today = True
        elif position == 1:
            if i >= cfg.hold_days:
                k_window = k_values[i - cfg.hold_days:i]
                d_window = d_values[i - cfg.hold_days:i]
                if (all(v > cfg.overbought_level for v in k_window)
                        and all(v > cfg.overbought_level for v in d_window)
                        and k_values[i] < cfg.overbought_level):
                    sell_price = close
                    sell_proceeds = sell_price * (1.0 - cfg.sell_fee_rate - cfg.sell_tax_rate)
                    gross = (sell_price - buy_price) / buy_price * 100.0
                    net = (sell_proceeds - buy_cost_per_unit) / buy_cost_per_unit * 100.0
                    trades.append(Trade(buy_date, buy_price, dates[i], sell_price, net, gross))
                    position = 0
                    sold_today = True

        if bought_today:
            equity = prev_equity * (1.0 - cfg.buy_fee_rate)
        elif position == 1 and i >= 1:
            equity = prev_equity * (closes[i] / closes[i - 1])
        elif sold_today and i >= 1:
            # 賣出價就是當天收盤價：先跟著漲跌，再扣賣出成本
            equity = prev_equity * (closes[i] / closes[i - 1]) * (
                1.0 - cfg.sell_fee_rate - cfg.sell_tax_rate)
        else:
            equity = prev_equity
        equity_curve.append(equity)
        if i >= 1 and prev_equity > 0:
            daily_returns_pct.append((equity - prev_equity) / prev_equity * 100.0)
        prev_equity = equity

    # 期末未平倉：以最後收盤價結算，計入賣出成本
    if position == 1:
        sell_price = closes[-1]
        sell_proceeds = sell_price * (1.0 - cfg.sell_fee_rate - cfg.sell_tax_rate)
        gross = (sell_price - buy_price) / buy_price * 100.0
        net = (sell_proceeds - buy_cost_per_unit) / buy_cost_per_unit * 100.0
        trades.append(Trade(buy_date, buy_price, dates[-1], sell_price, net, gross))
        equity_curve[-1] = equity_curve[-1] * (1.0 - cfg.sell_fee_rate - cfg.sell_tax_rate)

    total_return = (equity_curve[-1] - cfg.initial_capital) / cfg.initial_capital * 100.0

    # 買進持有對照組：第一天買進、最後一天賣出，同樣扣成本
    bh_buy_cost = closes[0] * (1.0 + cfg.buy_fee_rate)
    bh_sell = closes[-1] * (1.0 - cfg.sell_fee_rate - cfg.sell_tax_rate)
    bh_return = (bh_sell - bh_buy_cost) / bh_buy_cost * 100.0
    bh_equity = [cfg.initial_capital * (c / closes[0]) for c in closes]

    # 樣本內 / 樣本外切分
    split = max(1, int(n * cfg.in_sample_fraction))
    split = min(split, n - 1) if n > 1 else 1
    in_trades = [t for t in trades if t.sell_date <= dates[split - 1]]
    out_trades = [t for t in trades if t.sell_date > dates[split - 1]]
    in_sample = _summarise_segment(
        in_trades, equity_curve[0], equity_curve[split - 1], split, cfg)
    out_sample = _summarise_segment(
        out_trades, equity_curve[split - 1], equity_curve[-1], n - split, cfg)

    wins = [t for t in trades if t.return_pct > 0]
    losses = [t for t in trades if t.return_pct <= 0]

    return {
        "total_return_pct": round(total_return, 2),
        "annualized_return_pct": round(
            _annualized_return(total_return, n, cfg.trading_days_per_year), 2),
        "max_drawdown_pct": round(_max_drawdown(equity_curve), 2),
        "sharpe_ratio": round(
            _sharpe_ratio(daily_returns_pct, cfg.risk_free_rate_annual,
                          cfg.trading_days_per_year), 2),
        "total_trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 1) if trades else 0.0,
        "avg_win_pct": round(sum(t.return_pct for t in wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_pct": round(sum(t.return_pct for t in losses) / len(losses), 2) if losses else 0.0,
        "buy_and_hold_return_pct": round(bh_return, 2),
        "buy_and_hold_max_drawdown_pct": round(_max_drawdown(bh_equity), 2),
        "in_sample": in_sample,
        "out_sample": out_sample,
        "split_date": dates[split - 1],
        "equity_curve": [
            {"date": d, "equity": round(e, 2)} for d, e in zip(dates, equity_curve)
        ],
        "trades": [
            {
                "buy_date": t.buy_date,
                "buy_price": round(t.buy_price, 2),
                "sell_date": t.sell_date,
                "sell_price": round(t.sell_price, 2),
                "return_pct": round(t.return_pct, 2),
                "gross_return_pct": round(t.gross_return_pct, 2),
            }
            for t in trades
        ],
        "config": {
            "buy_kd": cfg.buy_kd,
            "hold_days": cfg.hold_days,
            "buy_fee_rate": cfg.buy_fee_rate,
            "sell_fee_rate": cfg.sell_fee_rate,
            "sell_tax_rate": cfg.sell_tax_rate,
            "in_sample_fraction": cfg.in_sample_fraction,
        },
    }
