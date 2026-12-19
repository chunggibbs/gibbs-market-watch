from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import time

import pandas as pd
import requests


SERIES_CONFIG: dict[str, dict[str, object]] = {
    "SP500": {"source": "yahoo", "ticker": "^GSPC", "scale": 1.0, "unit": "pts"},
    "SOFR": {"source": "fred", "scale": 100.0, "unit": "bp"},
    "IORB": {"source": "fred", "scale": 100.0, "unit": "bp"},
    "HY_OAS": {"source": "fred", "fred_id": "BAMLH0A0HYM2", "scale": 100.0, "unit": "bp"},
    "DFII10": {"source": "fred", "scale": 1.0, "unit": "%"},
    "RRPONTSYD": {"source": "fred", "scale": 1.0, "unit": "B USD"},
    "WRESBAL": {"source": "fred", "scale": 1.0, "unit": "B USD"},
    "WTREGEN": {"source": "fred", "scale": 1.0 / 1000.0, "unit": "B USD"},
    "WALCL": {"source": "fred", "scale": 1.0 / 1000.0, "unit": "B USD"},
    "MOVE": {"source": "yahoo", "ticker": "^MOVE", "scale": 1.0, "unit": "idx"},
}


def _series_from_df(dates: pd.Series, values: pd.Series, start_date: str) -> pd.Series:
    df = pd.DataFrame({
        "date": pd.to_datetime(dates, errors="coerce"),
        "value": pd.to_numeric(values, errors="coerce"),
    }).dropna(subset=["date", "value"])
    if df.empty:
        return pd.Series(dtype=float)
    s = df.groupby("date")["value"].last().sort_index()
    return s.loc[s.index >= pd.to_datetime(start_date)]


def fetch_fred_api(fred_id: str, start_date: str, api_key: str, timeout: int = 30, retries: int = 3) -> pd.Series:
    url = "https://api.stlouisfed.org/fred/series/observations"
    params = {
        "series_id": fred_id,
        "api_key": api_key,
        "file_type": "json",
        "observation_start": start_date,
    }
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
            resp.raise_for_status()
            obs = resp.json().get("observations", [])
            if not obs:
                return pd.Series(dtype=float)
            obs_df = pd.DataFrame(obs)
            return _series_from_df(obs_df["date"], obs_df["value"], start_date)
        except Exception as exc:
            print(f"[WARN] FRED API {fred_id} 第 {attempt}/{retries} 次失敗: {exc}")
            if attempt < retries:
                time.sleep(2 ** attempt)
    return pd.Series(dtype=float)


def fetch_fred_csv_fallback(fred_id: str, start_date: str, timeout: int = 40, retries: int = 2) -> pd.Series:
    urls = [
        f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fred_id}&cosd={start_date}",
        f"https://fred.stlouisfed.org/graph/csvdownload.csv?id={fred_id}",
    ]
    for attempt in range(1, retries + 1):
        url = urls[(attempt - 1) % len(urls)]
        try:
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
            resp.raise_for_status()
            df = pd.read_csv(io.StringIO(resp.text))
            date_col = "observation_date" if "observation_date" in df.columns else df.columns[0]
            val_col = fred_id if fred_id in df.columns else df.columns[1]
            return _series_from_df(df[date_col], df[val_col], start_date)
        except Exception as exc:
            print(f"[WARN] FRED CSV {fred_id} 第 {attempt}/{retries} 次失敗: {exc}")
            if attempt < retries:
                time.sleep(2 ** attempt)
    return pd.Series(dtype=float)


def fetch_nyfed_sofr(start_date: str, timeout: int = 30) -> pd.Series:
    try:
        url = "https://markets.newyorkfed.org/api/rates/secured/sofr/search.json"
        params = {"startDate": start_date}
        resp = requests.get(url, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        resp.raise_for_status()
        rows = resp.json().get("refRates", [])
        if not rows:
            return pd.Series(dtype=float)
        df = pd.DataFrame(rows)
        return _series_from_df(df["effectiveDate"], df["percentRate"], start_date)
    except Exception as exc:
        print(f"[WARN] NY Fed SOFR 抓取失敗: {exc}")
        return pd.Series(dtype=float)


def fetch_fred_one(fred_id: str, start_date: str) -> pd.Series:
    api_key = os.getenv("FRED_API_KEY", "").strip()
    if api_key:
        s = fetch_fred_api(fred_id, start_date=start_date, api_key=api_key)
        if not s.empty:
            return s

    if fred_id == "SOFR":
        s = fetch_nyfed_sofr(start_date=start_date)
        if not s.empty:
            return s

    return fetch_fred_csv_fallback(fred_id, start_date=start_date)


def fetch_yahoo_one(ticker: str, start_date: str, timeout: int = 30) -> pd.Series:
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(ticker)}"
        params = {
            "period1": int(pd.to_datetime(start_date).timestamp()),
            "period2": int(datetime.now(timezone.utc).timestamp()),
            "interval": "1d",
        }
        resp = requests.get(url, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        resp.raise_for_status()
        result = resp.json()["chart"]["result"][0]
        idx = pd.to_datetime(result["timestamp"], unit="s").tz_localize(None).normalize()
        closes = result["indicators"]["quote"][0]["close"]
        series = pd.Series(closes, index=idx).dropna()
        series = series[~series.index.duplicated(keep="last")].sort_index()
        return series.loc[series.index >= pd.to_datetime(start_date)]
    except Exception as exc:
        print(f"[WARN] {ticker} 抓取失敗: {exc}")
        return pd.Series(dtype=float)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch single liquidity or benchmark series.")
    parser.add_argument("--series", required=True, choices=sorted(SERIES_CONFIG.keys()))
    parser.add_argument("--start", default="2018-01-01")
    args = parser.parse_args()

    cfg = SERIES_CONFIG[args.series]
    scale = float(cfg["scale"])

    if cfg["source"] == "fred":
        fred_id = str(cfg.get("fred_id", args.series))
        series = fetch_fred_one(fred_id, start_date=args.start)
    else:
        series = fetch_yahoo_one(str(cfg["ticker"]), start_date=args.start)

    out_dir = Path("liquidity_lab/data")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{args.series.lower()}.csv"

    if series.empty:
        print(f"[RESULT] {args.series}: 未抓到有效資料（保留既有檔案不覆蓋）")
        return

    out_df = pd.DataFrame({
        "date": series.index.strftime("%Y-%m-%d"),
        "value": (series * scale).round(4),
    })
    out_df.to_csv(out_path, index=False)
    print(
        f"[OK] {args.series} ({cfg['unit']}): {out_df['date'].iloc[0]} ~ {out_df['date'].iloc[-1]} "
        f"| 筆數={len(out_df)} | 最新={out_df['value'].iloc[-1]} -> {out_path}"
    )


if __name__ == "__main__":
    main()
