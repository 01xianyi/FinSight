"""Stock search with disk + memory cache — loads once per day from Sina."""
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List

import akshare as ak
import pandas as pd

logger = logging.getLogger(__name__)

CACHE_FILE = Path(__file__).resolve().parent.parent / "cache" / "stock_list.json"
CACHE_TTL = 86400  # 24 hours

_stock_df: pd.DataFrame | None = None
_stock_loaded_at = 0.0


def _load_stock_list() -> pd.DataFrame:
    """Load stock list: disk cache → Sina fetch. 24h TTL."""
    global _stock_df, _stock_loaded_at
    if _stock_df is not None and time.time() - _stock_loaded_at < CACHE_TTL:
        return _stock_df

    # Try disk cache
    if CACHE_FILE.exists():
        try:
            cached = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if time.time() - cached.get("ts", 0) < CACHE_TTL:
                df = pd.DataFrame(cached["stocks"])
                _stock_df = df
                _stock_loaded_at = cached["ts"]
                logger.info("[STOCK_CACHE] 从磁盘加载: %d 只股票", len(df))
                return df
        except Exception:
            pass

    # Fetch from Sina
    logger.info("[STOCK_CACHE] 正在从 Sina 加载全量股票列表...")
    try:
        df = ak.stock_zh_a_spot()
        df = df[["代码", "名称"]].copy()
        df["pure_code"] = df["代码"].str.extract(r"(\d{6})")
        df["market"] = df["代码"].str[:2].map({"sh": "SH", "sz": "SZ", "bj": "BJ"})
        df["full_code"] = df["pure_code"] + "." + df["market"]

        # Save to disk
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps({
            "ts": time.time(),
            "stocks": df.to_dict(orient="records")
        }, ensure_ascii=False), encoding="utf-8")

        _stock_df = df
        _stock_loaded_at = time.time()
        logger.info("[STOCK_CACHE] 加载完成并写入磁盘: %d 只股票", len(df))
    except Exception as exc:
        logger.error("[STOCK_CACHE] 加载失败: %s", exc)
        # Fallback to disk cache regardless of TTL
        if CACHE_FILE.exists():
            try:
                cached = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
                df = pd.DataFrame(cached["stocks"])
                _stock_df = df
                _stock_loaded_at = time.time()
                logger.warning("[STOCK_CACHE] Sina失败，使用磁盘缓存(%d只, age=%.1fh)",
                               len(df), (time.time() - cached.get("ts", 0)) / 3600)
                return df
            except Exception as e2:
                logger.error("[STOCK_CACHE] 磁盘缓存也失败: %s", e2)
        _stock_df = pd.DataFrame(columns=["代码", "名称", "pure_code", "market", "full_code"])
    return _stock_df


def search_stocks(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Search stocks by code or name."""
    df = _load_stock_list()
    if df.empty or not query or not query.strip():
        return []

    q = query.strip().upper()
    import re
    q_escaped = re.escape(q)
    code_mask = df["pure_code"].str.contains(q_escaped, na=False) | df["full_code"].str.upper().str.contains(q_escaped, na=False)
    name_mask = df["名称"].str.contains(q_escaped, na=False)

    results = df[code_mask | name_mask].head(limit)
    return [
        {"code": row["full_code"], "name": row["名称"], "pure_code": row["pure_code"]}
        for _, row in results.iterrows()
    ]
