import logging
import os

import streamlit as st
import yfinance as yf
import pandas as pd
import ta
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from supabase import create_client, Client
import datetime

from src.strategy import STRATEGY_GENES, get_strategy_params
from src.data import get_etf_data
from src.backtest_v2 import BacktestConfig, run_backtest_v2
from src.dividends import dividend_calendar

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ==========================================
# 1. 網頁最基本初始化設定 (必須在最頂端)
# ==========================================
st.set_page_config(page_title="高股息 ETF 雲端決策面板", layout="wide")
st.title("📊 高股息 ETF 智慧決策面板")
st.subheader("基於自訂「除息後低檔撈底 ＆ 多天高檔鈍化抱緊」自適應最佳化策略")

# ==========================================
# 2. 雲端基地連線設定
# ==========================================
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://wgqwszdmvwfanrsghtcn.supabase.co")

if "SUPABASE_KEY" in st.secrets:
    SUPABASE_KEY = st.secrets["SUPABASE_KEY"]
else:
    SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
if not SUPABASE_KEY:
    st.error("尚未設定 SUPABASE_KEY，請在 Streamlit secrets 或環境變數設定後再使用。")
    st.stop()

@st.cache_resource
def init_supabase():
    return create_client(SUPABASE_URL, SUPABASE_KEY)

supabase: Client = init_supabase()

# ==========================================
# 3. 動態追蹤清單與定義
# ==========================================
# 策略參數已搬到 src/strategy.py，歷史資料抓取與 KD 計算已搬到 src/data.py，邏輯不變。
def load_watchlist_from_supabase():
    """從 Supabase 雲端資料庫動態載入使用者自訂的精選股清單"""
    try:
        response = supabase.table("user_watchlist").select("*").execute()
        if response.data:
            return {row['ticker']: row['display_name'] for row in response.data}
    except Exception as e:
        st.sidebar.error(f"⚠️ 讀取雲端追蹤清單失敗，已啟用本地備用方案。原因: {e}")

    # 備用底稿：若資料庫連線異常，提供預設四大天王防護
    return {
        "00929.TW": "復華台灣科技優息 (月配)",
        "00919.TW": "群益台灣精選高息 (季配)",
        "0056.TW": "元大高股息 (季配)",
        "00878.TW": "國泰永續高股息 (季配)"
    }

FEATURED_LIST = load_watchlist_from_supabase()

# ==========================================
# 5. 背景雲端雷達掃描邏輯 (隨使用者追蹤清單動態調整)
# ==========================================
def scan_and_save_signals():
    radar_data = []
    today_str = datetime.date.today().strftime('%Y-%m-%d')
    for ticker, name in FEATURED_LIST.items():
        params = get_strategy_params(ticker)
        buy_threshold = params["buy_kd"]
        hold_days = params["hold_days"]
        try:
            response = supabase.table("etf_signals").select("*").eq("ticker", ticker).eq("update_date", today_str).execute()
            if response.data:
                data = response.data[0]
                radar_data.append({"ticker": ticker, "price": float(data['price']), "k": float(data['k_value']), "d": float(data['d_value']), "status": data['signal_status']})
                continue
        except Exception as exc:
            logger.exception("讀取今日訊號失敗：%s", exc)
        df_scan = get_etf_data(ticker)
        if df_scan is not None:
            latest = df_scan.iloc[-1]
            prev = df_scan.iloc[-2]
            div_days = 999
            for i in range(len(df_scan)-1, -1, -1):
                if df_scan['Dividends'].iloc[i] > 0:
                    div_days = len(df_scan) - 1 - i
                    break
            status_text = "⚪ 觀望中"
            if div_days <= 20:
                low_z = False
                for j in range(max(0, len(df_scan)-5), len(df_scan)):
                    if df_scan['K'].iloc[j] < buy_threshold and df_scan['D'].iloc[j] < buy_threshold:
                        low_z = True
                if low_z and latest['K'] > latest['D'] and prev['K'] <= prev['D']:
                    status_text = f"🟢 ⚡ 買入訊號觸發(破{buy_threshold}金叉)"
            if len(df_scan) >= (hold_days + 1):
                k_w = df_scan['K'].iloc[-(hold_days+1):-1]
                d_w = df_scan['D'].iloc[-(hold_days+1):-1]
                if (k_w > 82).all() and (d_w > 82).all():
                    if latest['K'] < 82: status_text = f"🔴 🛑 賣出訊號觸發({hold_days}天鈍化結束)"
                elif (df_scan['K'].iloc[-hold_days:] > 82).all(): status_text = f"🔥 高檔狂飆抱緊({hold_days}天鈍化中)"
            try:
                insert_data = {"ticker": ticker, "price": float(latest['Close']), "k_value": float(latest['K']), "d_value": float(latest['D']), "signal_status": status_text, "update_date": today_str}
                supabase.table("etf_signals").insert(insert_data).execute()
            except Exception as exc:
                logger.exception("寫入今日訊號失敗：%s", exc)
            radar_data.append({"ticker": ticker, "price": float(latest['Close']), "k": float(latest['K']), "d": float(latest['D']), "status": status_text})
    return radar_data

# ==========================================
# 6. 核心回測引擎
# ==========================================
def run_backtest_5y_corrected(df_all, ticker):
    params = get_strategy_params(ticker)
    buy_threshold = params["buy_kd"]
    hold_days = params["hold_days"]
    df = df_all.copy()
    total_rows = len(df)
    backtest_start_index = max(9, total_rows - 1200)
    position = 0
    buy_price = 0
    trade_log = []
    start_balance = 1000000.0
    current_balance = start_balance
    earn_pcts = []
    loss_pcts = []
    for i in range(backtest_start_index, total_rows):
        current_date = df.index[i].strftime('%Y-%m-%d')
        div_days = 999
        for k in range(i, -1, -1):
            if df['Dividends'].iloc[k] > 0:
                div_days = i - k
                break
        if position == 0 and div_days <= 20:
            low_zone = False
            for j in range(i-4, i+1):
                if j >= 0 and df['K'].iloc[j] < buy_threshold and df['D'].iloc[j] < buy_threshold:
                    low_zone = True
            if low_zone and df['K'].iloc[i] > df['D'].iloc[i] and df['K'].iloc[i-1] <= df['D'].iloc[i-1]:
                position = 1
                buy_price = df['Close'].iloc[i]
                trade_log.append(f"🟢 \u3010\u8cb7\u5165\u3011日期: {current_date} | 價格: ${buy_price:.2f} (策略: 跌破 {buy_threshold} 撈底)")
        elif position == 1:
            k_window = df['K'].iloc[i - hold_days:i]
            d_window = df['D'].iloc[i - hold_days:i]
            if (k_window > 82).all() and (d_window > 82).all() and df['K'].iloc[i] < 82:
                position = 0
                sell_price = df['Close'].iloc[i]
                ret = (sell_price - buy_price) / buy_price * 100
                if ret > 0: earn_pcts.append(ret)
                else: loss_pcts.append(ret)
                current_balance = current_balance * (1 + ret / 100)
                trade_log.append(f"🔴 \u3010\u8ce3\u51fa\u3011日期: {current_date} | 價格: ${sell_price:.2f} | 本趟獲利: {ret:+.2f}% (策略: 滿足 {hold_days} 天鈍化)")
    if position == 1:
        sell_price = df['Close'].iloc[-1]
        ret = (sell_price - buy_price) / buy_price * 100
        if ret > 0: earn_pcts.append(ret)
        else: loss_pcts.append(ret)
        current_balance = current_balance * (1 + ret / 100)
        trade_log.append(f"🔒 \u3010\u672a\u5e73\u5009\u7d50\u7b97\u3011價格: ${sell_price:.2f} | 帳面效益: {ret:+.2f}%")
    total_trades = len(earn_pcts) + len(loss_pcts)
    strategy_return = ((current_balance - start_balance) / start_balance) * 100
    if total_trades > 0:
        win_rate = (len(earn_pcts) / total_trades) * 100
        avg_earn = sum(earn_pcts) / len(earn_pcts) if earn_pcts else 0.0
        avg_loss = sum(loss_pcts) / len(loss_pcts) if loss_pcts else 0.0
    else:
        win_rate, avg_earn, avg_loss = 0.0, 0.0, 0.0
    return {
        "total_return": strategy_return,
        "total_trades": total_trades,
        "win_rate": win_rate,
        "avg_earn": avg_earn,
        "avg_loss": avg_loss,
        "logs": trade_log,
        "actual_days": total_rows,
        "buy_threshold": buy_threshold,
        "hold_days": hold_days
    }

# ==========================================
# 7. 前端畫面佈局與渲染
# ==========================================
current_radar = scan_and_save_signals()

st.markdown("### 📋 今日高股息戰情總覽表")
summary_df = pd.DataFrame(current_radar)
if not summary_df.empty:
    summary_df.columns = ["ETF代號", "今日收盤價", "今日 K 值", "今日 D 值", "策略操作提示"]
    st.dataframe(summary_df.set_index("ETF代號"), use_container_width=True)
st.divider()

st.markdown("### 📡 全自動雲端策略雷達 (Supabase 已同步)")
with st.expander("🔔 展開查看今日所有高股息操作建議", expanded=True):
    buy_column, sell_column, hold_column = st.columns(3)
    with buy_column:
        st.markdown("#### 📥 🟢 買入訊號觸發")
        buys = [item for item in current_radar if "買入" in item['status']]
        if buys:
            for item in buys: st.success(f"⚡ **{item['ticker']}** ({item['price']:.2f}元)\n\n*{item['status']}*")
        else: st.caption("🟢 今日暫無股票觸發買入點")
    with sell_column:
        st.markdown("#### 📤 🔴 賣出訊號觸發")
        sells = [item for item in current_radar if "賣出" in item['status']]
        if sells:
            for item in sells: st.error(f"🛑 **{item['ticker']}** ({item['price']:.2f}元)\n\n*{item['status']}*")
        else: st.caption("🔴 今日暫無股票觸發賣出點")
    with hold_column:
        st.markdown("#### 🔥 多頭波段請抱緊")
        holds = [item for item in current_radar if "抱緊" in item['status']]
        if holds:
            for item in holds: st.warning(f"🚀 **{item['ticker']}** ({item['price']:.2f}元)\n\n*{item['status']}*")
        else: st.caption("⚪ 今日暫無股票處於飆速鈍化區")

# ==========================================
# 側邊欄控制面板 (整合個人化新增/刪除後台)
# ==========================================
st.sidebar.header("🔍 模式與個股搜尋")
mode = st.sidebar.radio("請選擇操作模式", ["精選個股主頁 (按鈕切換)", "自訂搜尋個股分析"])
st.sidebar.markdown("---")
st.sidebar.header("🛠️ 精選股自訂後台")

with st.sidebar.expander("➕ 新增股票至精選清單"):
    new_ticker = st.text_input("輸入台股代碼 (如: 00915)", key="add_input").strip()
    new_name = st.text_input("輸入股票名稱 (如: 凱基優選高股息)", key="add_name").strip()
    if st.button("確認加入", use_container_width=True):
        if new_ticker and new_name:
            full_ticker = new_ticker.upper() if new_ticker.upper().endswith(".TW") else f"{new_ticker.upper()}.TW"
            try:
                supabase.table("user_watchlist").insert({"ticker": full_ticker, "display_name": new_name}).execute()
                st.success(f"✅ {full_ticker} 已成功編入雲端清單！")
                st.rerun()
            except Exception as e:
                st.error(f"新增失敗，代碼可能重複：{e}")
        else:
            st.warning("填寫不完整，請同時輸入代碼與中文名稱。")

with st.sidebar.expander("➖ 從精選清單中移出"):
    if FEATURED_LIST:
        delete_target = st.selectbox("請選擇要移出的標的", list(FEATURED_LIST.keys()))
        if st.button("確認刪除移出", type="primary", use_container_width=True):
            try:
                supabase.table("user_watchlist").delete().eq("ticker", delete_target).execute()
                st.success(f"🗑️ {delete_target} 已從雲端清單中移除！")
                st.rerun()
            except Exception as e:
                st.error(f"移除失敗: {e}")
    else:
        st.caption("目前追蹤清單空空如也")

def render_etf_dashboard(ticker, display_name):
    df = get_etf_data(ticker)
    if df is None:
        st.error(f"❌ 無法取得 {ticker} 的歷史數據。")
        return
    latest_day = df.iloc[-1]
    prev_day = df.iloc[-2]
    st.markdown(f"## 🏢 {ticker} - {display_name}")
    # v2 回測要用到的專屬參數，先在按鈕區塊之前取好，避免 NameError
    params = get_strategy_params(ticker)
    b1, b2 = st.columns([0.3, 0.7])
    with b1:
        run_btn = st.button(f"🏃‍♂️ 一鍵模擬回測 {ticker} 專屬績效", key=f"btn_{ticker}")
    if run_btn:
        with st.spinner("🚀 自適應複利量化回測引擎運行中..."):
            res = run_backtest_5y_corrected(df, ticker)
            st.info(f"🧬 **\u3010\u5927\u6578\u64da\u5c0b\u5bf6\u6821\u6b63\u6210\u529f\u3011**：此標的已啟用專屬客製化基因組合 ➔ **買入：跌破 {res['buy_threshold']} 撈底** | **賣出：高檔強勢鈍化滿 {res['hold_days']} 天轉弱出場**。")
            if res['actual_days'] < 1200:
                st.warning(f"⚠️ **\u3010\u4e0a\u5e02\u672a\u6eff\u4e94\u5e74\u63d0\u793a\u3011**：上市至今僅有 `{res['actual_days']}` 個交易日，數據為其自上市日至今的實際模擬結果。")
            st.markdown("### 📊 策略回測核心報告")
            kpi_col1, kpi_col2, kpi_col3 = st.columns(3)
            kpi_col4, kpi_col5 = st.columns(2)
            with kpi_col1:
                st.metric(label="💰 策略總報酬率", value=f"{res['total_return']:+.2f}%")
            with kpi_col2:
                st.metric(label="📊 總交易次數", value=f"{res['total_trades']} 次")
            with kpi_col3:
                st.metric(label="🎯 策略總勝率", value=f"{res['win_rate']:.1f}%")
            with kpi_col4:
                st.success(f"🟢 平均每次賺取：{res['avg_earn']:+.2f}%")
            with kpi_col5:
                st.error(f"🔴 平均每次虧損：{res['avg_loss']:.2f}%")
            with st.expander("📋 檢視詳細歷史進出場歷史明細"):
                for log in res['logs']: st.write(log)
            # v2 回測（扣交易成本，含最大回撤 / 夏普值 / 買進持有 / 樣本內外）
            try:
                res_v2 = run_backtest_v2(
                    [d.strftime("%Y-%m-%d") for d in df.index],
                    df["Close"].tolist(), df["K"].tolist(), df["D"].tolist(),
                    (df["Dividends"] > 0).tolist(),
                    BacktestConfig(buy_kd=params["buy_kd"], hold_days=params["hold_days"]),
                )
            except Exception as exc:
                logger.exception("v2 回測失敗：%s", exc)
                res_v2 = None
            if res_v2 is not None:
                st.markdown("### 📊 v2 回測報告（已扣交易成本）")
                v1, v2, v3 = st.columns(3)
                with v1:
                    st.metric(label="📉 最大回撤", value=f"{res_v2['max_drawdown_pct']:.2f}%")
                with v2:
                    st.metric(label="📈 年化報酬", value=f"{res_v2['annualized_return_pct']:+.2f}%")
                with v3:
                    st.metric(label="⚖️ 夏普值", value=f"{res_v2['sharpe_ratio']:.2f}")
                v4, v5 = st.columns(2)
                with v4:
                    st.metric(label="🛒 買進持有報酬", value=f"{res_v2['buy_and_hold_return_pct']:+.2f}%")
                with v5:
                    st.metric(label="💰 v2 策略總報酬", value=f"{res_v2['total_return_pct']:+.2f}%")
                st.info(
                    f"樣本內（{res_v2['split_date']} 之前）：報酬 {res_v2['in_sample']['total_return_pct']:+.2f}%、"
                    f"勝率 {res_v2['in_sample']['win_rate_pct']:.1f}%｜"
                    f"樣本外：報酬 {res_v2['out_sample']['total_return_pct']:+.2f}%、"
                    f"勝率 {res_v2['out_sample']['win_rate_pct']:.1f}%"
                )
                st.caption("回測結果為歷史模擬，不保證未來獲利；樣本外表現請與樣本內分開看。")
        st.divider()
    m1, m2 = st.columns(2)
    with m1:
        st.metric(label="今日收盤價", value=f"${latest_day['Close']:.2f}", delta=f"{(latest_day['Close'] - prev_day['Close']):.2f}")
    with m2:
        st.markdown(f"**📍 今日 KD 狀態:** `K = {latest_day['K']:.1f}` | `D = {latest_day['D']:.1f}` (專屬買點門檻: {params['buy_kd']})")
    # 股息日曆（歷史紀錄整理，不是下次除息日預測）
    div_dates = [d.strftime("%Y-%m-%d") for d in df.index[df["Dividends"] > 0]]
    div_amounts = df.loc[df["Dividends"] > 0, "Dividends"].tolist()
    div_info = dividend_calendar(div_dates, div_amounts)
    if div_info["last_dividend_date"]:
        st.caption(
            f"最近一次除息：{div_info['last_dividend_date']}（{div_info['days_since_last_dividend']} 天前）｜"
            f"近 12 個月配息合計：{div_info['total_dividends_12m']}"
        )
    else:
        st.caption("目前無配息紀錄。")
    df_plot = df.tail(120)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.6, 0.4], vertical_spacing=0.05)
    fig.add_trace(go.Candlestick(x=df_plot.index, open=df_plot['Open'], high=df_plot['High'], low=df_plot['Low'], close=df_plot['Close'], name="K線"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_plot.index, y=df_plot['MA22'], line=dict(color='orange', width=1.5), name="22日均線"), row=1, col=1)
    for date, row in df_plot.iterrows():
        if row['Dividends'] > 0: fig.add_vline(x=date, line_width=1.5, line_dash="dash", line_color="green", row=1, col=1)
    fig.add_trace(go.Scatter(x=df_plot.index, y=df_plot['K'], line=dict(color='blue', width=1.5), name="K值"), row=2, col=1)
    fig.add_trace(go.Scatter(x=df_plot.index, y=df_plot['D'], line=dict(color='fuchsia', width=1.5), name="D值"), row=2, col=1)
    fig.add_hline(y=82, line_width=1, line_dash="dot", line_color="red", row=2, col=1)
    fig.add_hline(y=params['buy_kd'], line_width=1, line_dash="dot", line_color="green", row=2, col=1)
    fig.update_layout(height=480, xaxis_rangeslider_visible=False, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, use_container_width=True)

# 底部渲染主邏輯
if mode == "精選個股主頁 (按鈕切換)":
    st.info("💡 **\u3010\u5be6\u6230\u64cd\u76e4\u9326\u56ca\u3011** 下方技術線圖中，**開頭綠色垂直虛線**代表\u3010\u9664\u606f\u65e5\u3011。下方 KD 圖中，**紅色點虛線**為 82 出場防守線，**綠色點虛線**為該個股專屬的最佳撈底警戒線。")
    if FEATURED_LIST:
        tab_titles = [f"📈 {ticker}" for ticker in FEATURED_LIST.keys()]
        tabs = st.tabs(tab_titles)
        for i, (ticker, name) in enumerate(FEATURED_LIST.items()):
            with tabs[i]: render_etf_dashboard(ticker, name)
    else:
        st.warning("🌵 您的追蹤清單目前沒有任何股票，請使用左下角的管理後台新增股票！")
else:
    search_input = st.sidebar.text_input("輸入台股代碼 (例如: 00940)", value="00940")
    search_input_full = search_input.strip() if search_input.endswith(".TW") else f"{search_input.strip()}.TW"
    params_search = get_strategy_params(search_input_full)
    if search_input_full in STRATEGY_GENES:
        st.info(f"💡 **\u3010\u5be6\u6230\u64cd\u76e4\u9326\u56ca\u3011** 偵測到已建檔明星個股！已自動載入 **{search_input_full}** 專屬最佳化參數 ➔ 跌破 {params_search['buy_kd']} 撈底、高檔鈍化 {params_search['hold_days']} 天賣出。")
    else:
        st.info(f"💡 **\u3010\u5be6\u6230\u64cd\u76e4\u9326\u56ca\u3011** 此為全新未建檔個股，已自動啟用大眾安全防護參數 ➔ 跌破 35 撈底、高檔鈍化 4 天賣出。")
    render_etf_dashboard(search_input_full, "自訂搜尋個股分析")
