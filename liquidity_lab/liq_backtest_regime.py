from pathlib import Path
import pandas as pd
import numpy as np

DATA_DIR = Path("liquidity_lab/data")
OUT_CSV = DATA_DIR / "regime_aligned.csv"
OUT_SUMMARY = DATA_DIR / "regime_summary.csv"


def load_series(filename: str, col_name: str) -> pd.Series:
    path = DATA_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"找不到資料檔: {path}")
    df = pd.read_csv(path)
    # 自動相容常見欄位命名（date/DATE, value/VALUE/close/Close）
    date_col = next((c for c in df.columns if c.lower() in ("date", "observation_date")), df.columns[0])
    val_col = next(
        (c for c in df.columns if c.lower() in ("value", "close", "adj close", "adj_close", col_name.lower())),
        df.columns[-1],
    )
    df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
    df[val_col] = pd.to_numeric(df[val_col], errors="coerce")
    s = (
        df.dropna(subset=[date_col, val_col])
        .drop_duplicates(subset=[date_col], keep="last")
        .sort_values(date_col)
        .set_index(date_col)[val_col]
    )
    s.name = col_name
    return s


def main() -> None:
    sp500 = load_series("sp500.csv", "SP500")
    walcl = load_series("walcl.csv", "WALCL")
    wtregen = load_series("wtregen.csv", "WTREGEN")
    rrp = load_series("rrpontsyd.csv", "RRPONTSYD")
    wresbal = load_series("wresbal.csv", "WRESBAL")
    sofr = load_series("sofr.csv", "SOFR")
    iorb = load_series("iorb.csv", "IORB")
    move = load_series("move.csv", "MOVE")

    # 單位防呆：若 WRESBAL 仍是百萬美元原始值 (>100,000)，除以 1,000 換算為 B USD
    if wresbal.max() > 100_000:
        wresbal = wresbal / 1000.0
        print("[INFO] 已將 WRESBAL 除以 1,000 換算為 B USD")

    # 以 SP500 交易日為基準軸，週頻與不同起算日以 ffill() 對齊
    df = pd.DataFrame(index=sp500.index)
    for s in [sp500, walcl, wtregen, rrp, wresbal, sofr, iorb, move]:
        df = df.join(s.reindex(df.index.union(s.index)).sort_index().ffill().reindex(df.index))

    # 計算核心衍生指標
    df["Net_Liq"] = df["WALCL"] - df["WTREGEN"] - df["RRPONTSYD"]
    df["Net_Liq_Chg_20D"] = df["Net_Liq"].pct_change(20) * 100.0  # %
    df["SOFR_IORB_Spread"] = df["SOFR"] - df["IORB"]  # bp
    df["MOVE_60D_MA"] = df["MOVE"].rolling(60).mean()

    # 計算 S&P 500 遠期報酬 (%)
    for h in (5, 20, 60):
        df[f"FWD_{h}D"] = (df["SP500"].shift(-h) / df["SP500"] - 1.0) * 100.0

    # 輸出完整對齊檔
    df.to_csv(OUT_CSV, index_label="date")
    print(f"[OK] 已輸出對齊資料: {OUT_CSV} (筆數={len(df)}, 區間={df.index.min().date()} ~ {df.index.max().date()})")

    # Regime 驗證窗口：取三項指標同時有效的區間（主要自 IORB 開始 2021-07-29 起）
    valid = df.dropna(subset=["Net_Liq_Chg_20D", "SOFR_IORB_Spread", "MOVE_60D_MA"]).copy()
    valid["T_NetLiq"] = (valid["Net_Liq_Chg_20D"] < 0).astype(int)
    valid["T_Spread"] = (valid["SOFR_IORB_Spread"] > 0).astype(int)
    valid["T_MOVE"] = (valid["MOVE"] > valid["MOVE_60D_MA"]).astype(int)
    valid["Tight_Count"] = valid["T_NetLiq"] + valid["T_Spread"] + valid["T_MOVE"]

    print(f"\n=== Regime 驗證區間: {valid.index.min().date()} ~ {valid.index.max().date()} (N={len(valid)}) ===")
    print("轉緊條件: Net_Liq_20D < 0 | SOFR-IORB > 0 bp | MOVE > 60D MA\n")

    rows = []
    for k in [0, 1, 2, 3]:
        sub = valid[valid["Tight_Count"] == k]
        row = {"Tight_Count": k, "N": len(sub)}
        for h in (5, 20, 60):
            s = sub[f"FWD_{h}D"].dropna()
            row[f"Mean_{h}D_%"] = round(s.mean(), 3) if len(s) else np.nan
            row[f"WinRate_{h}D_%"] = round((s > 0).mean() * 100.0, 1) if len(s) else np.nan
        rows.append(row)

    summary_df = pd.DataFrame(rows)
    summary_df.to_csv(OUT_SUMMARY, index=False)
    print(summary_df.to_string(index=False))

    # 印出最新一日狀態
    latest = valid.iloc[-1]
    print("\n=== 最新一日狀態 ===")
    print(
        f"日期: {valid.index[-1].date()} | Net_Liq={latest['Net_Liq']:.1f}B ({latest['Net_Liq_Chg_20D']:+.2f}% 20D) | "
        f"SOFR-IORB={latest['SOFR_IORB_Spread']:+.1f}bp | MOVE={latest['MOVE']:.2f} (60MA={latest['MOVE_60D_MA']:.2f}) | "
        f"Tight_Count={int(latest['Tight_Count'])}/3"
    )


if __name__ == "__main__":
    main()
