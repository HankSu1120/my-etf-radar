"""資料抓取與 KD 計算模組。

* ``compute_kd`` 是純函數：只吃收盤 / 最高 / 最低價序列，
  回傳 K、D 序列，方便寫測試，不用連網。
* ``get_etf_data`` 才負責連 Yahoo Finance，下載失敗時回傳 None，
  並把原因用 logging 記下來，不再默默吞掉例外。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def compute_kd(closes, highs, lows, period: int = 9):
    """用 9 日 RSV 遞迴算 K、D（與原本 app.py 的算法一致）。

    前 ``period`` 天沒有足夠資料時，K、D 先填 50.0。
    回傳 (k_values, d_values)，長度與輸入相同。
    """
    n = len(closes)
    k_list = [50.0] * n
    d_list = [50.0] * n
    for i in range(period, n):
        window_low = min(lows[i - period + 1:i + 1])
        window_high = max(highs[i - period + 1:i + 1])
        if window_high == window_low:
            continue
        rsv = 100.0 * (closes[i] - window_low) / (window_high - window_low)
        k_list[i] = (2.0 / 3.0) * k_list[i - 1] + (1.0 / 3.0) * rsv
        d_list[i] = (2.0 / 3.0) * d_list[i - 1] + (1.0 / 3.0) * k_list[i]
    return k_list, d_list


def get_etf_data(ticker: str):
    """從 Yahoo Finance 下載歷史資料，回傳整理好的 DataFrame，失敗回傳 None。

    這個函數才 import yfinance / pandas，測試 compute_kd 時不需要裝它們。
    """
    try:
        import yfinance as yf
        import pandas as pd
    except ImportError as exc:  # 套件沒裝時明確報錯，不吞掉
        logger.error("缺少 yfinance / pandas，請先安裝 requirements.txt：%s", exc)
        return None

    try:
        etf = yf.Ticker(ticker)
        df = etf.history(period="max", auto_adjust=True)
        if df.empty or len(df) < 22:
            logger.warning("%s 歷史資料不足（少於 22 筆）", ticker)
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        cleaned = pd.DataFrame(index=df.index)
        for col in ("Open", "High", "Low", "Close", "Volume"):
            if col in df.columns:
                cleaned[col] = df[col].iloc[:, 0] if isinstance(df[col], pd.DataFrame) else df[col]
            else:
                cleaned[col] = 0.0
        if "Dividends" in df.columns:
            cleaned["Dividends"] = (
                df["Dividends"].iloc[:, 0]
                if isinstance(df["Dividends"], pd.DataFrame) else df["Dividends"]
            )
        else:
            cleaned["Dividends"] = 0.0

        cleaned["MA22"] = cleaned["Close"].rolling(window=22).mean()
        k_values, d_values = compute_kd(
            cleaned["Close"].tolist(),
            cleaned["High"].tolist(),
            cleaned["Low"].tolist(),
        )
        cleaned["K"] = k_values
        cleaned["D"] = d_values
        return cleaned.dropna()
    except Exception as exc:  # 明確記錄，不再 bare except: pass
        logger.exception("下載 %s 歷史資料失敗：%s", ticker, exc)
        return None
