from __future__ import annotations

from datetime import datetime, timezone
import io
import json
from pathlib import Path
import time
from typing import Any

import numpy as np
import pandas as pd
import requests


# ---------------------------------------------------------------------------
# 1. 指標設定與單位標準化規格
#    - 金額統一為十億美元 (Billion USD)
#    - 利率與利差統一為基點 (bp)，10年期實質利率保留百分比 (%)
# ---------------------------------------------------------------------------
FRED_SERIES: dict[str, dict[str, Any]] = {
    "WALCL": {
        "name": "Fed Total Assets",
        "freq": "W",
        "scale": 1.0 / 1000.0,  # Millions -> Billions
        "unit": "B USD",
    },
    "WTREGEN": {
        "name": "Treasury General Account (TGA)",
        "freq": "W",
        "scale": 1.0 / 1000.0,  # Millions -> Billions
        "unit": "B USD",
    },
    "RRPONTSYD": {
        "name": "Overnight Reverse Repurchase (ON RRP)",
        "freq": "D",
        "scale": 1.0,  # Billions -> Billions
        "unit": "B USD",
    },
    "WRESBAL": {
        "name": "Reserve Balances with Federal Reserve Banks",
        "freq": "W",
        "scale": 1.0,  # Billions -> Billions
        "unit": "B USD",
    },
    "SOFR": {
        "name": "Secured Overnight Financing Rate",
        "freq": "D",
        "scale": 100.0,  # % -> bp
        "unit": "bp",
    },
    "IORB": {
        "name": "Interest on Reserve Balances",
        "freq": "D",
        "scale": 100.0,  # % -> bp
        "unit": "bp",
    },
    "BAMLH0A0HYM2": {
        "name": "ICE BofA US High Yield Index OAS",
        "freq": "D",
        "scale": 100.0,  # % -> bp
        "unit": "bp",
    },
    "DFII10": {
        "name": "10-Year Treasury Inflation-Indexed Security (Real Yield)",
        "freq": "D",
        "scale": 1.0,  # % -> %
        "unit": "%",
    },
}


def _parse_fred_csv(csv_text: str, series_id: str, start_date: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(csv_text))
    date_col = "observation_date" if "observation_date" in df.columns else df.columns[0]
    val_col = series_id if series_id in df.columns else df.columns[1]

    df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
    df[val_col] = pd.to_numeric(df[val_col], errors="coerce")
    df = df.dropna(subset=[date_col]).set_index(date_col).sort_index()

    s = df[val_col].loc[df.index >= pd.to_datetime(start_date)]
    s.name = series_id
    return s


def _load_cached_series(series_id: str, start_date: str, cache_dir: Path) -> pd.Series | None:
    """從既有輸出檔案讀取歷史快取作為備援（未縮放前的原始單位）。"""
    for filename in ("liquidity_daily.csv", "liquidity_weekly_wed.csv"):
        path = cache_dir / filename
        if path.exists():
            try:
                df = pd.read_csv(path, index_col=0, parse_dates=True)
                if series_id in df.columns:
                    s = pd.to_numeric(df[series_id], errors="coerce").dropna()
                    s = s.loc[s.index >= pd.to_datetime(start_date)]
                    if not s.empty:
                        s.name = series_id
                        return s
            except Exception:
                continue
    return None


def fetch_fred_series(
    series_id: str,
    start_date: str,
    cache_dir: Path | None = None,
    timeout: int = 45,
    max_retries: int = 3,
) -> pd.Series:
    """
    免 API Key 抓取 FRED 序列（做法 1：單一指標失敗不中斷整支腳本）：
    1. 交替嘗試 csvdownload.csv 與 fredgraph.csv
    2. 全部重試失敗後若有本地快取則回退使用快取
    3. 仍無資料則印出警告並回傳空 Series，讓其餘指標繼續執行
    """
    urls = [
        f"https://fred.stlouisfed.org/graph/csvdownload.csv?id={series_id}",
        f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}",
    ]
    headers = {"User-Agent": "Mozilla/5.0"}

    for attempt in range(1, max_retries + 1):
        url = urls[(attempt - 1) % len(urls)]
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            s = _parse_fred_csv(resp.text, series_id=series_id, start_date=start_date)
            if not s.empty:
                return s
            raise ValueError(f"{series_id} 回傳資料為空")
        except Exception as exc:
            if attempt < max_retries:
                sleep_sec = min(2**attempt, 8)
                print(
                    f"[WARN] {series_id} 第 {attempt}/{max_retries} 次抓取失敗（{url}）：{exc}，"
                    f"{sleep_sec}s 後重試..."
                )
                time.sleep(sleep_sec)
            else:
                print(f"[WARN] {series_id} 連續 {max_retries} 次抓取失敗（{exc}）")

    if cache_dir is not None:
        cached = _load_cached_series(series_id=series_id, start_date=start_date, cache_dir=cache_dir)
        if cached is not None:
            print(
                f"[WARN] {series_id} 改用本地快取備援"
                f"（最新日期：{cached.index.max().strftime('%Y-%m-%d')}）"
            )
            return cached

    print(f"[WARN] {series_id} 暫無可用資料，略過並以 NaN 繼續執行其餘指標。")
    return pd.Series(dtype=float, name=series_id)


def fetch_yahoo_move(start_date: str, timeout: int = 30) -> pd.Series | None:
    """可選抓取 Yahoo Finance ^MOVE 指數（若失敗不中斷主流程）。"""
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/%5EMOVE"
        params = {
            "period1": int(pd.to_datetime(start_date).timestamp()),
            "period2": int(datetime.now(timezone.utc).timestamp()),
            "interval": "1d",
        }
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(url, params=params, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        result = payload["chart"]["result"][0]
        timestamps = result["timestamp"]
        closes = result["indicators"]["quote"][0]["close"]
        idx = pd.to_datetime(timestamps, unit="s").tz_localize(None).normalize()
        s = pd.Series(closes, index=idx, name="MOVE").dropna()
        s = s[~s.index.duplicated(keep="last")].sort_index()
        return s
    except Exception as exc:
        print(f"[WARN] ^MOVE 抓取略過：{exc}")
        return None


def add_calendar_flags(df: pd.DataFrame) -> pd.DataFrame:
    """標記月底前後 2 個交易日與季底前後 3 個交易日，降低結算日雜訊。"""
    out = df.copy()
    idx = out.index

    next_month = idx.to_series().shift(-1).dt.to_period("M")
    curr_month = idx.to_series().dt.to_period("M")
    is_month_last = curr_month != next_month
    is_quarter_last = is_month_last & idx.month.isin([3, 6, 9, 12])

    month_end_flag = pd.Series(False, index=idx)
    quarter_end_flag = pd.Series(False, index=idx)
    for shift in range(-2, 3):
        month_end_flag = month_end_flag | is_month_last.shift(shift, fill_value=False)
    for shift in range(-3, 4):
        quarter_end_flag = quarter_end_flag | is_quarter_last.shift(shift, fill_value=False)

    out["is_month_end"] = month_end_flag.astype(bool)
    out["is_quarter_end"] = quarter_end_flag.astype(bool)
    return out


def consecutive_true_streak(cond: pd.Series) -> pd.Series:
    """計算布林條件連續成立的天數。"""
    c = cond.fillna(False).astype(bool)
    groups = (~c).cumsum()
    return c.groupby(groups).cumsum().astype(int)


def classify_spread_signal(spread_bp: float | None) -> tuple[str, str]:
    """SOFR - IORB 利差燈號（初始監控門檻）。"""
    if spread_bp is None or np.isnan(spread_bp):
        return "⚪", "資料不足"
    if spread_bp <= 0:
        return "🟢", "未見明顯回購融資壓力"
    if spread_bp <= 5:
        return "🟡", "輕微壓力"
    if spread_bp <= 10:
        return "🟠", "資金偏緊"
    if spread_bp <= 20:
        return "🔴", "資金壓力明顯"
    return "🔴", "高度警戒"


def classify_hy_oas_signal(oas_bp: float | None) -> tuple[str, str]:
    """High Yield OAS 信用利差燈號（初始監控門檻）。"""
    if oas_bp is None or np.isnan(oas_bp):
        return "⚪", "資料不足"
    if oas_bp < 300:
        return "🟢", "信用市場樂觀"
    if oas_bp <= 400:
        return "🟢", "信用市場相對穩定"
    if oas_bp <= 500:
        return "🟡", "風險偏好下降"
    if oas_bp <= 700:
        return "🟠", "信用市場承壓"
    if oas_bp <= 1000:
        return "🔴", "信用壓力嚴重"
    return "🔴", "極端信用壓力"


def classify_overall_regime(row: pd.Series) -> tuple[str, str]:
    """
    三核心綜合狀態機（銀行準備金 WRESBAL、SOFR - IORB、High Yield OAS）：
    - 🟢 資金寬鬆
    - 🟡 流動性轉弱
    - 🟠 資金緊俏
    - 🔴 流動性危機警戒
    """
    res_4w = row.get("WRESBAL_4W_chg", np.nan)
    res_13w = row.get("WRESBAL_13W_chg", np.nan)
    spread = row.get("SOFR_IORB_spread_bp", np.nan)
    streak_10bp = row.get("SOFR_spread_gt10bp_streak", 0)
    hy_oas = row.get("BAMLH0A0HYM2", np.nan)
    hy_20d_chg = row.get("BAMLH0A0HYM2_20D_chg", np.nan)

    if (
        (pd.notna(res_13w) and res_13w < -150)
        and ((pd.notna(streak_10bp) and streak_10bp >= 2) or (pd.notna(hy_oas) and hy_oas > 500))
    ):
        return "🔴", "流動性危機警戒"

    if (
        (pd.notna(res_4w) and res_4w < 0)
        and (
            (pd.notna(spread) and spread > 5)
            or (pd.notna(hy_oas) and hy_oas > 400)
            or (pd.notna(hy_20d_chg) and hy_20d_chg >= 50)
        )
    ):
        return "🟠", "資金緊俏"

    if pd.notna(res_4w) and res_4w < 0:
        return "🟡", "流動性轉弱"

    if (
        (pd.isna(res_4w) or res_4w >= 0)
        and (pd.isna(spread) or spread <= 5)
        and (pd.isna(hy_oas) or hy_oas <= 400)
    ):
        return "🟢", "資金寬鬆"

    return "🟡", "流動性轉弱"


def build_liquidity_dataset(
    start_date: str = "2024-01-01",
    cache_dir: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    建立每日資料表 (daily_df) 與每週三對齊的週頻核心表 (weekly_wed_df)。
    """
    raw_series: dict[str, pd.Series] = {}
    for idx_i, (code, meta) in enumerate(FRED_SERIES.items()):
        if idx_i > 0:
            time.sleep(0.5)
        s = fetch_fred_series(code, start_date=start_date, cache_dir=cache_dir)
        raw_series[code] = s * meta["scale"] if not s.empty else s

    move_s = fetch_yahoo_move(start_date=start_date)
    if move_s is not None and not move_s.empty:
        raw_series["MOVE"] = move_s

    all_dates = pd.date_range(
        start=pd.to_datetime(start_date),
        end=pd.Timestamp.today().normalize(),
        freq="D",
    )
    daily = pd.DataFrame(index=all_dates)
    daily.index.name = "date"

    for code in list(FRED_SERIES.keys()) + ["MOVE"]:
        s = raw_series.get(code)
        if s is None or s.empty:
            daily[code] = np.nan
            continue
        aligned = s.reindex(all_dates)
        if (code in FRED_SERIES and FRED_SERIES[code]["freq"] == "D") or code == "MOVE":
            aligned = aligned.ffill()
        daily[code] = aligned

    daily = add_calendar_flags(daily)

    daily["SOFR_IORB_spread_bp"] = daily["SOFR"] - daily["IORB"]
    daily["SOFR_spread_gt5bp_streak"] = consecutive_true_streak(daily["SOFR_IORB_spread_bp"] > 5.0)
    daily["SOFR_spread_gt10bp_streak"] = consecutive_true_streak(daily["SOFR_IORB_spread_bp"] > 10.0)
    daily["BAMLH0A0HYM2_20D_chg"] = daily["BAMLH0A0HYM2"].diff(20)
    daily["BAMLH0A0HYM2_60D_chg"] = daily["BAMLH0A0HYM2"].diff(60)
    daily["DFII10_20D_chg_pct"] = daily["DFII10"].diff(20)

    wed_dates = all_dates[all_dates.weekday == 2]
    weekly = pd.DataFrame(index=wed_dates)
    weekly.index.name = "week_wed"

    for code in ["WALCL", "WTREGEN", "RRPONTSYD", "WRESBAL"]:
        s = raw_series.get(code)
        if s is None or s.empty:
            weekly[code] = np.nan
        else:
            weekly[code] = s.reindex(wed_dates, method="ffill", limit=7)

    if weekly[["WALCL", "WTREGEN", "RRPONTSYD"]].notna().any().all():
        weekly["Net_Liquidity_B"] = weekly["WALCL"] - weekly["WTREGEN"] - weekly["RRPONTSYD"]
    else:
        weekly["Net_Liquidity_B"] = np.nan

    for col in ["Net_Liquidity_B", "WRESBAL", "WALCL", "WTREGEN", "RRPONTSYD"]:
        weekly[f"{col}_1W_chg"] = weekly[col].diff(1)
        weekly[f"{col}_4W_chg"] = weekly[col].diff(4)
        weekly[f"{col}_13W_chg"] = weekly[col].diff(13)

    weekly["Net_Liquidity_26W_MA"] = weekly["Net_Liquidity_B"].rolling(26, min_periods=13).mean()
    weekly["Net_Liquidity_vs_26W_MA_B"] = weekly["Net_Liquidity_B"] - weekly["Net_Liquidity_26W_MA"]
    weekly["WRESBAL_26W_MA"] = weekly["WRESBAL"].rolling(26, min_periods=13).mean()

    weekly_cols = [c for c in weekly.columns if c not in ["WALCL", "WTREGEN", "RRPONTSYD", "WRESBAL"]]
    mapped_weekly = weekly[weekly_cols].reindex(all_dates, method="ffill")
    for col in weekly_cols:
        daily[col] = mapped_weekly[col]

    daily["WRESBAL_latest_wed"] = weekly["WRESBAL"].reindex(all_dates, method="ffill")

    regimes = daily.apply(classify_overall_regime, axis=1)
    daily["regime_light"] = [r[0] for r in regimes]
    daily["regime_label"] = [r[1] for r in regimes]

    return daily, weekly


def export_outputs(daily: pd.DataFrame, weekly: pd.DataFrame, out_dir: Path) -> dict[str, Any]:
    """輸出 Parquet / CSV 與最新快照 JSON。"""
    out_dir.mkdir(parents=True, exist_ok=True)

    valid_daily = daily.dropna(subset=["SOFR", "IORB", "BAMLH0A0HYM2", "DFII10"], how="all").copy()
    if valid_daily.empty:
        valid_daily = daily.copy()

    valid_daily.to_csv(out_dir / "liquidity_daily.csv", index=True)
    weekly.to_csv(out_dir / "liquidity_weekly_wed.csv", index=True)

    try:
        valid_daily.to_parquet(out_dir / "liquidity_daily.parquet", index=True)
        weekly.to_parquet(out_dir / "liquidity_weekly_wed.parquet", index=True)
    except Exception as exc:
        print(f"[INFO] Parquet 略過（需安裝 pyarrow 或 fastparquet）：{exc}")

    latest_row = valid_daily.iloc[-1]
    valid_wed = weekly.dropna(subset=["WRESBAL"], how="all")
    latest_wed_row = valid_wed.iloc[-1] if not valid_wed.empty else weekly.iloc[-1]

    spread_val = (
        float(latest_row["SOFR_IORB_spread_bp"])
        if pd.notna(latest_row["SOFR_IORB_spread_bp"])
        else None
    )
    hy_val = float(latest_row["BAMLH0A0HYM2"]) if pd.notna(latest_row["BAMLH0A0HYM2"]) else None
    spread_light, spread_note = classify_spread_signal(spread_val)
    hy_light, hy_note = classify_hy_oas_signal(hy_val)

    def _f(val: Any, digits: int = 2) -> float | None:
        if val is None or pd.isna(val):
            return None
        return round(float(val), digits)

    snapshot: dict[str, Any] = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest_observation_date": latest_row.name.strftime("%Y-%m-%d"),
        "latest_wed_benchmark": latest_wed_row.name.strftime("%Y-%m-%d"),
        "overall_regime": {
            "light": latest_row["regime_light"],
            "label": latest_row["regime_label"],
            "disclaimer": "Monitoring signal only, not a direct buy/sell signal.",
        },
        "funding_cost": {
            "SOFR_bp": _f(latest_row.get("SOFR")),
            "IORB_bp": _f(latest_row.get("IORB")),
            "SOFR_minus_IORB_bp": _f(spread_val),
            "light": spread_light,
            "interpretation": spread_note,
            "streak_gt_5bp_days": int(latest_row.get("SOFR_spread_gt5bp_streak", 0)),
            "streak_gt_10bp_days": int(latest_row.get("SOFR_spread_gt10bp_streak", 0)),
            "is_month_end_window": bool(latest_row.get("is_month_end", False)),
            "is_quarter_end_window": bool(latest_row.get("is_quarter_end", False)),
        },
        "liquidity_quantity_wed": {
            "Net_Liquidity_B": _f(latest_wed_row.get("Net_Liquidity_B")),
            "Net_Liquidity_1W_chg_B": _f(latest_wed_row.get("Net_Liquidity_B_1W_chg")),
            "Net_Liquidity_4W_chg_B": _f(latest_wed_row.get("Net_Liquidity_B_4W_chg")),
            "Net_Liquidity_13W_chg_B": _f(latest_wed_row.get("Net_Liquidity_B_13W_chg")),
            "Net_Liquidity_26W_MA_B": _f(latest_wed_row.get("Net_Liquidity_26W_MA")),
            "Net_Liquidity_vs_26W_MA_B": _f(latest_wed_row.get("Net_Liquidity_vs_26W_MA_B")),
            "WRESBAL_B": _f(latest_wed_row.get("WRESBAL")),
            "WRESBAL_4W_chg_B": _f(latest_wed_row.get("WRESBAL_4W_chg")),
            "WRESBAL_13W_chg_B": _f(latest_wed_row.get("WRESBAL_13W_chg")),
            "WALCL_B": _f(latest_wed_row.get("WALCL")),
            "WTREGEN_B": _f(latest_wed_row.get("WTREGEN")),
            "RRPONTSYD_B": _f(latest_wed_row.get("RRPONTSYD")),
        },
        "market_stress": {
            "High_Yield_OAS_bp": _f(hy_val),
            "light": hy_light,
            "interpretation": hy_note,
            "HY_OAS_20D_chg_bp": _f(latest_row.get("BAMLH0A0HYM2_20D_chg")),
            "HY_OAS_60D_chg_bp": _f(latest_row.get("BAMLH0A0HYM2_60D_chg")),
            "Real_10Y_pct": _f(latest_row.get("DFII10")),
            "Real_10Y_20D_chg_pct": _f(latest_row.get("DFII10_20D_chg_pct")),
            "MOVE": _f(latest_row.get("MOVE")),
        },
    }

    with open(out_dir / "liquidity_latest.json", "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

    return snapshot


def main() -> None:
    out_dir = Path("data/liquidity")
    daily, weekly = build_liquidity_dataset(start_date="2024-01-01", cache_dir=out_dir)
    snap = export_outputs(daily, weekly, out_dir=out_dir)

    print(f"最新觀測日: {snap['latest_observation_date']}（週三基準: {snap['latest_wed_benchmark']}）")
    print(f"綜合燈號: {snap['overall_regime']['light']} {snap['overall_regime']['label']}")
    print(
        f"SOFR - IORB: {snap['funding_cost']['SOFR_minus_IORB_bp']} bp "
        f"{snap['funding_cost']['light']}（連續 >5bp: {snap['funding_cost']['streak_gt_5bp_days']} 天）"
    )
    print(
        f"Net Liquidity: {snap['liquidity_quantity_wed']['Net_Liquidity_B']} B "
        f"(4W: {snap['liquidity_quantity_wed']['Net_Liquidity_4W_chg_B']} B, "
        f"13W: {snap['liquidity_quantity_wed']['Net_Liquidity_13W_chg_B']} B) | "
        f"準備金: {snap['liquidity_quantity_wed']['WRESBAL_B']} B"
    )
    print(
        f"HY OAS: {snap['market_stress']['High_Yield_OAS_bp']} bp "
        f"{snap['market_stress']['light']} (20D: {snap['market_stress']['HY_OAS_20D_chg_bp']} bp) | "
        f"10Y實質利率: {snap['market_stress']['Real_10Y_pct']}%"
    )
    print(f"已輸出至: {out_dir.resolve()}")


if __name__ == "__main__":
    main()
