"""股息日曆 helper：純函數，不連網、不依賴 Streamlit。

輸入是歷史配息紀錄（日期字串 + 每單位配息金額），
輸出下一檔（最近一次）除息日、距離今天天數、最近幾次配息，
給 app.py 的介面或回測報告顯示用。

注意：這裡算的是「最近一次除息日到今天的天數」與「歷史配息」，
不是預測下一次除息日。ETF 的除息頻率（月配 / 季配）不同，
不要把「上次除息 + 固定間隔」當成保證會發生的下次除息日。
"""

from __future__ import annotations

from datetime import date


def _parse_date(value: str) -> date:
    year, month, day = (int(part) for part in value.split("-"))
    return date(year, month, day)


def dividend_calendar(dividend_dates, dividend_amounts, today: str | None = None) -> dict:
    """整理股息日曆。

    dividend_dates: 除息日字串 list，例如 ["2026-01-15", "2026-02-16"]
    dividend_amounts: 對應的每單位配息金額 list，例如 [0.11, 0.12]
    today: 今天日期字串，預設用系統今天（傳入字串方便測試）。

    回傳：
    * last_dividend_date：最近一次除息日（無紀錄時為 None）
    * days_since_last_dividend：距離最近一次除息日的天數（無紀錄時為 None）
    * recent_dividends：最近 5 次配息（日期、金額），由新到舊
    * total_dividends_12m：最近 12 個月內的配息總額（以 today 推算）
    * dividend_count：配息紀錄總筆數
    """
    if len(dividend_dates) != len(dividend_amounts):
        raise ValueError("dividend_dates 與 dividend_amounts 長度必須一致")

    ref = _parse_date(today) if today else date.today()
    records = [
        {"date": d, "amount": float(a)}
        for d, a in zip(dividend_dates, dividend_amounts)
        if a is not None and float(a) > 0
    ]
    records.sort(key=lambda r: r["date"])
    if not records:
        return {
            "last_dividend_date": None,
            "days_since_last_dividend": None,
            "recent_dividends": [],
            "total_dividends_12m": 0.0,
            "dividend_count": 0,
        }

    last = records[-1]
    last_date = _parse_date(last["date"])
    recent = list(reversed(records[-5:]))
    total_12m = sum(
        r["amount"] for r in records
        if (ref - _parse_date(r["date"])).days <= 365
        and (ref - _parse_date(r["date"])).days >= 0
    )
    return {
        "last_dividend_date": last["date"],
        "days_since_last_dividend": (ref - last_date).days,
        "recent_dividends": recent,
        "total_dividends_12m": round(total_12m, 4),
        "dividend_count": len(records),
    }
