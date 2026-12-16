import json
from pathlib import Path
import pandas as pd

data_dir = Path("data/liquidity")
json_path = data_dir / "liquidity_latest.json"
daily_path = data_dir / "liquidity_daily.csv"
weekly_path = data_dir / "liquidity_weekly_wed.csv"

print("=== 1. 檔案存在性檢查 ===")
for p in (json_path, daily_path, weekly_path):
    print(f"{p}: {'存在' if p.exists() else '缺少'} ({p.stat().st_size if p.exists() else 0} bytes)")

if not json_path.exists():
    raise SystemExit("[STOP] 找不到 liquidity_latest.json，無法繼續。")

print("\n=== 2. liquidity_latest.json 內容與空值檢查 ===")
with open(json_path, encoding="utf-8") as f:
    snap = json.load(f)

print(json.dumps(snap, ensure_ascii=False, indent=2))

# 扁平化檢查所有數值欄位是否為 None
none_fields: list[str] = []

def _scan_none(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            _scan_none(v, f"{prefix}.{k}" if prefix else k)
    elif obj is None:
        none_fields.append(prefix)

_scan_none(snap)
print("\n為 None 的欄位:", none_fields if none_fields else "無（全部有值）")

print("\n=== 3. 歷史表欄位起迄與有效筆數檢查 ===")
if daily_path.exists():
    ddf = pd.read_csv(daily_path, index_col=0, parse_dates=True)
    print(f"Daily 總列數: {len(ddf)} | 索引起迄: {ddf.index.min().date()} ~ {ddf.index.max().date()}")
    check_cols = [
        "WALCL", "WTREGEN", "RRPONTSYD", "WRESBAL",
        "SOFR", "IORB", "SOFR_IORB_spread_bp",
        "BAMLH0A0HYM2", "DFII10", "MOVE", "Net_Liquidity_B"
    ]
    for col in [c for c in check_cols if c in ddf.columns]:
        s = ddf[col].dropna()
        if s.empty:
            print(f"  [缺漏] {col}: 全部為 NaN")
        else:
            print(
                f"  [有值] {col}: {s.index.min().date()} ~ {s.index.max().date()} "
                f"| 有效筆數={len(s)} | 最新={s.iloc[-1]:.2f}"
            )
