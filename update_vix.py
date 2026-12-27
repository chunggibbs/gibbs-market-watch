from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

OUTPUT_PATH = Path("vix_data.json")
LOOKBACK_PERIOD = "2y"
MAX_ROWS = 400


def fetch_vix_rows() -> list[dict[str, float | str]]:
    df = yf.download(
        "^VIX",
        period=LOOKBACK_PERIOD,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=False,
    )
    if df is None or df.empty:
        raise RuntimeError("yfinance 未回傳 ^VIX 資料")

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    close_col = "Close" if "Close" in df.columns else "Adj Close"
    if close_col not in df.columns:
        raise RuntimeError(f"找不到收盤價欄位，現有欄位：{list(df.columns)}")

    sub = df[[close_col]].copy()
    sub = sub.dropna()
    sub.index = pd.to_datetime(sub.index).strftime("%Y-%m-%d")
    sub = sub[~sub.index.duplicated(keep="last")].sort_index()

    rows: list[dict[str, float | str]] = []
    for date_str, val in sub[close_col].items():
        close_val = float(val)
        if pd.notna(close_val) and close_val > 0:
            rows.append({"date": str(date_str), "close": round(close_val, 2)})

    if not rows:
        raise RuntimeError("清理後沒有有效的 VIX 交易日資料")

    return rows[-MAX_ROWS:]


def main() -> None:
    rows = fetch_vix_rows()
    payload = {
        "symbol": "^VIX",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "latest_date": rows[-1]["date"],
        "latest_close": rows[-1]["close"],
        "data": rows,
    }
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(rows)} rows to {OUTPUT_PATH} (latest: {rows[-1]['date']} {rows[-1]['close']})")


if __name__ == "__main__":
    main()
