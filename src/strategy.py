"""策略參數模組：各 ETF 的 KD 撈底門檻與高檔鈍化持有天數。

原本寫在 app.py 裡的 STRATEGY_GENES 搬到這裡，app.py 改成
``from src.strategy import STRATEGY_GENES, get_strategy_params``，
回測模組與介面共用同一份參數，避免兩邊寫死、改了一邊忘了另一邊。
"""

STRATEGY_GENES = {
    "00929.TW": {"buy_kd": 33, "hold_days": 3},  # 33 買、3 天快閃
    "00919.TW": {"buy_kd": 39, "hold_days": 5},  # 39 買、5 天死抱
    "0056.TW": {"buy_kd": 32, "hold_days": 5},  # 32 買、5 天長抱
    "00878.TW": {"buy_kd": 39, "hold_days": 3},  # 39 買、3 天周轉
    "00940.TW": {"buy_kd": 35, "hold_days": 4},  # 元大台灣價值高息
    "00915.TW": {"buy_kd": 30, "hold_days": 5},  # 凱基優選高股息 30
    "00918.TW": {"buy_kd": 32, "hold_days": 4},  # 大華優利高填息 30
    "00713.TW": {"buy_kd": 28, "hold_days": 5},  # 元大台灣高息低波
    "DEFAULT": {"buy_kd": 35, "hold_days": 4},  # 陌生個股：大眾安全防護參數
}


def get_strategy_params(ticker: str) -> dict:
    """依代號取專屬參數，未建檔的個股回傳 DEFAULT。"""
    return STRATEGY_GENES.get(ticker, STRATEGY_GENES["DEFAULT"])
