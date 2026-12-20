import json
import logging
import os
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib import error, request
from urllib.parse import urlencode

import akshare as ak
import pandas as pd

# curl_cffi (used by some akshare sources) cannot resolve SSL CA bundles when
# the path contains non-ASCII characters.  Copy certifi's bundle to a safe
# temp location at import time so it is always available.
def _ensure_ascii_ca_bundle() -> None:
    if os.environ.get("CURL_CA_BUNDLE"):
        return
    try:
        import certifi
        src = certifi.where()
        if all(ord(c) < 128 for c in src):
            os.environ["CURL_CA_BUNDLE"] = src
            return
        tmp = Path(tempfile.gettempdir()) / "fin_cacert.pem"
        if not tmp.exists():
            shutil.copy2(src, tmp)
        os.environ["CURL_CA_BUNDLE"] = str(tmp)
    except Exception:
        pass

_ensure_ascii_ca_bundle()


def _drop_dead_proxy() -> None:
    """如果环境里残留的代理已经连不上，就不要让 akshare 走它。

    本机常见的代理软件退出后会把 HTTP(S)_PROXY 留在环境里，之后所有
    数据请求都会报 "目标计算机积极拒绝"，页面看起来像"这家公司没数据"。
    """
    import socket
    from urllib.parse import urlparse

    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key)
        if not value:
            continue
        try:
            parsed = urlparse(value if "://" in value else "http://" + value)
            host, port = parsed.hostname, parsed.port or 8080
            if not host:
                continue
            with socket.create_connection((host, port), timeout=1.0):
                pass
        except Exception:
            logging.getLogger(__name__).warning("环境变量 %s=%s 无法连接，已忽略该代理", key, value)
            for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
                os.environ.pop(name, None)
            return


_drop_dead_proxy()

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE_DIR / "cache"
CACHE_DIR.mkdir(exist_ok=True)
CACHE_TTL_MINUTES = 30
WEB_FALLBACK_URLS = {
    "eastmoney_quote": "https://quote.eastmoney.com/concept/",
    "xueqiu_stock": "https://xueqiu.com/S/",
    "eastmoney_search_api": "https://searchapi.eastmoney.com/api/suggest/get",
}

SH_CODE_PREFIXES = ("600", "601", "603", "605", "688")
SZ_CODE_PREFIXES = ("000", "001", "002", "003", "300")
BJ_CODE_PREFIXES = (
    "430", "830", "831", "832", "833", "834", "835", "836", "837", "838", "839",
    "870", "871", "872", "873", "874", "875", "876", "877", "878", "879",
    "920",  # 北交所 2024 年起启用的 920 代码段
)


def normalize_stock_code(stock_code: str) -> Dict[str, str]:
    raw = (stock_code or "").strip().upper()
    if not raw:
        raise ValueError("stock_code 不能为空")

    token = raw.replace(".", "")
    pure = "".join(ch for ch in token if ch.isdigit())
    pure = pure[-6:] if len(pure) >= 6 else pure

    if pure.startswith(SH_CODE_PREFIXES):
        market = "SH"
        ak_prefix = "sh"
        xq_prefix = "SH"
    elif pure.startswith(SZ_CODE_PREFIXES):
        market = "SZ"
        ak_prefix = "sz"
        xq_prefix = "SZ"
    elif pure.startswith(BJ_CODE_PREFIXES):
        market = "BJ"
        ak_prefix = "bj"
        xq_prefix = "BJ"
    else:
        market = "UNKNOWN"
        ak_prefix = ""
        xq_prefix = ""

    return {
        "raw": raw,
        "pure": pure,
        "market": market,
        "full_code": f"{pure}.{market}" if market != "UNKNOWN" else pure,
        "ak_code": pure,
        "prefixed_code": f"{ak_prefix}{pure}" if ak_prefix else pure,
        "xq_code": f"{xq_prefix}{pure}" if xq_prefix else pure,
    }


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_float(value: Any) -> Any:
    try:
        if value is None or value == "":
            return None
        number = float(value)
        # NaN / Infinity 不是合法 JSON，统一转为 None，避免前端 JSON.parse 失败
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number
    except Exception:
        return value


def _safe_int(value: Any) -> Any:
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except Exception:
        return value


def _component_cache_path(pure_code: str, component: str) -> Path:
    return CACHE_DIR / f"{pure_code}_{component}.json"


def _bundle_cache_path(pure_code: str) -> Path:
    return CACHE_DIR / f"{pure_code}.json"


def _is_cache_valid(generated_at: str, ttl_minutes: Optional[int] = None) -> bool:
    if not generated_at:
        return False
    try:
        created = datetime.strptime(generated_at, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return False
    ttl = CACHE_TTL_MINUTES if ttl_minutes is None else ttl_minutes
    return datetime.now() - created <= timedelta(minutes=ttl)


def _load_json_cache(cache_path: Path) -> Dict[str, Any]:
    if not cache_path.exists():
        return {}
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("读取缓存失败 %s: %s", cache_path.name, exc)
        return {}


def _save_json_cache(cache_path: Path, payload: Dict[str, Any]) -> None:
    try:
        cache_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("写入缓存失败 %s: %s", cache_path.name, exc)


def _default_component_payload(component: str, cache_path: Path) -> Dict[str, Any]:
    defaults = {
        "spot": {},
        "history": {"records": [], "summary": {}},
        "financial": {"latest": {}, "records": []},
        "industry": {},
        "web_search": {"records": [], "summary": {}},
        "macro": {"indicators": [], "available_count": 0, "failed": [], "generated_at": ""},
        "industry_board": {"boards": [], "matched": None, "top_gainers": [], "top_losers": [],
                           "summary": {}, "generated_at": ""},
        "notices": {"records": [], "generated_at": ""},
        "research": {"records": [], "rating_summary": {}, "total": 0, "generated_at": ""},
    }
    return {
        "component": component,
        "data": defaults[component],
        "generated_at": "",
        "success": False,
        "used_cache": False,
        "cache_path": str(cache_path),
        "error": "",
    }


def _load_component_cache(pure_code: str, component: str) -> Dict[str, Any]:
    cache_path = _component_cache_path(pure_code, component)
    payload = _load_json_cache(cache_path)
    if not payload:
        return _default_component_payload(component, cache_path)
    if not _is_cache_valid(payload.get("generated_at", "")):
        return _default_component_payload(component, cache_path)
    payload.setdefault("component", component)
    payload.setdefault("cache_path", str(cache_path))
    payload["used_cache"] = True
    return payload


def _save_component_cache(pure_code: str, component: str, data: Dict[str, Any], success: bool, error_message: str) -> Dict[str, Any]:
    cache_path = _component_cache_path(pure_code, component)
    payload = {
        "component": component,
        "data": data,
        "generated_at": _now_str(),
        "success": success,
        "used_cache": False,
        "cache_path": str(cache_path),
        "error": error_message,
    }
    _save_json_cache(cache_path, payload)
    return payload


def _error_message(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


ProgressCallback = Optional[Callable[[Dict[str, Any]], None]]


def _fetch_component_with_cache(
    stock_code: str,
    component: str,
    fetcher: Callable[[str], Dict[str, Any]],
    force_refresh: bool,
    progress: ProgressCallback = None,
) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    if not force_refresh:
        cached = _load_component_cache(normalized["pure"], component)
        if cached.get("used_cache"):
            if progress:
                progress({"component": component, "state": "cached"})
            return cached

    if progress:
        progress({"component": component, "state": "running"})
    try:
        data = fetcher(stock_code)
        payload = _save_component_cache(normalized["pure"], component, data, True, "")
        if progress:
            progress({"component": component, "state": "done"})
        return payload
    except Exception as exc:
        logger.warning("获取 %s 失败: %s", component, exc)
        cached = _load_component_cache(normalized["pure"], component)
        if cached.get("used_cache"):
            cached["error"] = _error_message(exc)
            if progress:
                progress({"component": component, "state": "failed", "error": cached["error"][:120]})
            return cached
        fallback_data = _default_component_payload(component, _component_cache_path(normalized["pure"], component))["data"]
        if progress:
            progress({"component": component, "state": "failed", "error": _error_message(exc)[:120]})
        return _save_component_cache(normalized["pure"], component, fallback_data, False, _error_message(exc))


def _select_spot_row(df: pd.DataFrame, pure_code: str, market: str) -> Dict[str, Any]:
    """从 Sina 格式的 spot 数据中选取指定股票（代码格式如 sh600519, sz000001）"""
    if df.empty:
        raise ValueError(f"实时行情为空: {pure_code}")
    # Sina source: 代码 format is sh600519, sz000001, bj920000
    market_prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(market, "")
    full_code = f"{market_prefix}{pure_code}" if market_prefix else pure_code
    code_series = df["代码"].astype(str)
    matched = df.loc[code_series == full_code]
    if matched.empty:
        raise ValueError(f"未在实时行情中找到股票: {pure_code} (full={full_code})")
    return matched.iloc[0].to_dict()


def _fetch_spot_dataframe(normalized: Dict[str, str]) -> pd.DataFrame:
    """使用 Sina 数据源获取实时行情（东方财富源被服务器 IP 封禁）"""
    return ak.stock_zh_a_spot()


def _safe_get_individual_info(symbol: str) -> Dict[str, Any]:
    try:
        info_df = ak.stock_individual_info_em(symbol=symbol)
    except Exception as exc:
        logger.debug("获取个股信息失败(预期内, Eastmoney封IP) %s: %s", symbol, exc)
        return {}
    if info_df.empty or "item" not in info_df.columns or "value" not in info_df.columns:
        return {}
    return {str(row["item"]): row["value"] for _, row in info_df.iterrows()}


def fetch_company_profile_cninfo(stock_code: str) -> Dict[str, Any]:
    """巨潮资讯公司概况：提供「所属行业」「主营业务」，无需 token。

    雪球与东方财富的个股资料接口在部分网络环境下不可用（分别要求 token / 被墙），
    行业字段拿不到会直接影响行业板块匹配与提示词中的行业判断，因此单独走巨潮兜底。
    """
    normalized = normalize_stock_code(stock_code)
    cache_path = _component_cache_path(normalized["pure"], "profile_cninfo")
    cached = _load_json_cache(cache_path)
    if cached and _is_cache_valid(cached.get("generated_at", ""), 24 * 60):
        return cached.get("data", {})
    try:
        df = ak.stock_profile_cninfo(symbol=normalized["pure"])
        if df is None or df.empty:
            return {}
        row = df.iloc[0]
        data = {
            "industry": str(row.get("所属行业") or "").strip(),
            "main_business": str(row.get("主营业务") or "").strip(),
            "intro": str(row.get("机构简介") or "").strip()[:600],
            "market": str(row.get("所属市场") or "").strip(),
            "generated_at": _now_str(),
        }
        _save_json_cache(cache_path, {"data": data, "generated_at": _now_str()})
        return data
    except Exception as exc:
        logger.warning("巨潮公司概况获取失败 %s: %s", normalized["pure"], exc)
        return {}


def _safe_get_company_profile(normalized: Dict[str, str]) -> Dict[str, Any]:
    try:
        profile_df = ak.stock_individual_basic_info_xq(symbol=normalized["xq_code"])
    except Exception as exc:
        logger.debug("获取公司概况失败(预期内, 雪球API变更) %s: %s", normalized["xq_code"], exc)
        return {}
    if profile_df is None or profile_df.empty:
        return {}
    # Xueqiu API may return {"data": [...]} or {"item": [...], "value": [...]}
    if "item" in profile_df.columns and "value" in profile_df.columns:
        return {str(row["item"]): row["value"] for _, row in profile_df.iterrows()}
    # Fallback: try to flatten whatever columns exist
    result = {}
    for _, row in profile_df.iterrows():
        for col in profile_df.columns:
            result[str(col)] = row[col]
    return result


def _http_get_json(url: str) -> Dict[str, Any]:
    req = request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json,text/plain,*/*",
        },
        method="GET",
    )
    opener = request.build_opener(request.ProxyHandler({}))
    with opener.open(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _safe_get_eastmoney_search(normalized: Dict[str, str]) -> Dict[str, Any]:
    secid = f"{1 if normalized['market'] == 'SH' else 0}.{normalized['pure']}"
    url = (
        f"{WEB_FALLBACK_URLS['eastmoney_search_api']}?input={normalized['pure']}&type=14"
    )
    token = os.getenv("EASTMONEY_SEARCH_TOKEN")
    query = url + "&" + urlencode({"token": token}) if token else url
    try:
        payload = _http_get_json(query)
    except Exception as exc:
        logger.warning("Eastmoney search fallback failed %s: %s", normalized["pure"], type(exc).__name__)
        return {"query_url": url, "secid": secid, "matches": []}

    matches = payload.get("QuotationCodeTable", {}).get("Data", []) or []
    simplified = []
    for item in matches[:5]:
        simplified.append(
            {
                "code": item.get("Code"),
                "name": item.get("Name"),
                "pin_yin": item.get("PinYin"),
                "market": item.get("SecurityTypeName"),
                "quote_id": item.get("QuoteID"),
            }
        )
    return {"query_url": url, "secid": secid, "matches": simplified}


def fetch_stock_spot(stock_code: str) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    spot_df = _fetch_spot_dataframe(normalized)
    row = _select_spot_row(spot_df, normalized["pure"], normalized["market"])
    info_map = _safe_get_individual_info(normalized["pure"])

    # Sina source has: 代码, 名称, 最新价, 涨跌额, 涨跌幅, 买入, 卖出, 昨收, 今开, 最高, 最低, 成交量, 成交额, 时间戳
    # Missing vs Eastmoney: 换手率, 总市值, 流通市值, 市盈率-动态, 市净率, 60日涨跌幅, 量比, 振幅
    # Fill missing from individual_info if available (though Eastmoney info is also blocked)
    latest_price = _safe_float(row.get("最新价"))

    return {
        "代码": normalized["pure"],
        "名称": row.get("名称") or info_map.get("股票简称") or "",
        "最新价": latest_price,
        "涨跌幅": _safe_float(row.get("涨跌幅")),
        "换手率": _safe_float(info_map.get("换手率")),  # Sina source doesn't have this
        "总市值": _safe_float(info_map.get("总市值")),   # Sina source doesn't have this
        "流通市值": _safe_float(info_map.get("流通市值")),  # Sina source doesn't have this
        "市盈率-动态": _safe_float(info_map.get("市盈率-动态")),  # Sina source doesn't have this
        "市净率": _safe_float(info_map.get("市净率")),    # Sina source doesn't have this
        "涨跌额": _safe_float(row.get("涨跌额")),
        "成交量": _safe_float(row.get("成交量")),
        "成交额": _safe_float(row.get("成交额")),
        "振幅": None,  # Sina source doesn't have this
        "最高": _safe_float(row.get("最高")),
        "最低": _safe_float(row.get("最低")),
        "今开": _safe_float(row.get("今开")),
        "昨收": _safe_float(row.get("昨收")),
        "量比": None,  # Sina source doesn't have this
        "60日涨跌幅": None,  # Sina source doesn't have this
        "年初至今涨跌幅": None,  # Sina source doesn't have this
        "总股本": _safe_float(info_map.get("总股本")),
        "流通股": _safe_float(info_map.get("流通股")),
        "行业": info_map.get("行业", ""),
        "上市时间": str(info_map.get("上市时间", "")),
    }


def fetch_stock_history(stock_code: str, days: int = 180) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    start_date = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    end_date = datetime.now().strftime("%Y%m%d")
    # 使用 Tencent 数据源（东方财富源被服务器 IP 封禁）
    # Tencent format: sh600519, sz000001, bj920000
    market_prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(normalized["market"], "")
    symbol = f"{market_prefix}{normalized['pure']}" if market_prefix else normalized["pure"]
    df = ak.stock_zh_a_hist_tx(
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
    )

    if df.empty:
        raise ValueError(f"历史行情为空: {normalized['pure']}")

    # Tencent source uses English column names; rename to Chinese for consistency
    df = df.rename(columns={
        "date": "日期", "open": "开盘", "close": "收盘",
        "high": "最高", "low": "最低", "amount": "成交额",
    })
    # Compute derived fields that Tencent source doesn't provide
    df["涨跌额"] = df["收盘"].diff()
    df["涨跌幅"] = (df["收盘"].pct_change() * 100).round(2)

    numeric_columns = ["开盘", "收盘", "最高", "最低", "成交额", "涨跌幅", "涨跌额"]
    for col in numeric_columns:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    first_close = _safe_float(df.iloc[0]["收盘"])
    last_close = _safe_float(df.iloc[-1]["收盘"])
    pct_change = None
    if isinstance(first_close, float) and first_close:
        pct_change = round((last_close - first_close) / first_close * 100, 2)

    summary = {
        "start_date": str(df.iloc[0]["日期"]),
        "end_date": str(df.iloc[-1]["日期"]),
        "first_close": first_close,
        "last_close": last_close,
        "period_pct_change": pct_change,
        "period_high": _safe_float(df["最高"].max()),
        "period_low": _safe_float(df["最低"].min()),
        "avg_amount": _safe_float(df["成交额"].tail(20).mean()),
        "avg_pct_change": _safe_float(df["涨跌幅"].tail(20).mean()),
    }
    window = df.tail(30)
    w_first = _safe_float(window.iloc[0]["收盘"])
    w_last = _safe_float(window.iloc[-1]["收盘"])
    if isinstance(w_first, float) and w_first:
        summary["recent_30d_pct_change"] = round((w_last - w_first) / w_first * 100, 2)
        summary["recent_30d_start_date"] = str(window.iloc[0]["日期"])
    records = df.tail(120).to_dict(orient="records")
    return {
        "records": json.loads(json.dumps(records, ensure_ascii=False, default=str)),
        "summary": summary,
    }


def fetch_financial_summary(stock_code: str) -> Dict[str, Any]:
    """获取财务摘要 - 优先使用 Sina stock_financial_abstract（东方财富源被封禁）"""
    normalized = normalize_stock_code(stock_code)
    info_map = _safe_get_individual_info(normalized["pure"])
    profile_map = _safe_get_company_profile(normalized)

    # 从 Sina 源获取真实财务指标
    fin_metrics = {}
    try:
        fa_df = ak.stock_financial_abstract(symbol=normalized["pure"])
        if not fa_df.empty and "指标" in fa_df.columns:
            # 前两列是「选项 / 指标」，其后为报告期，按从新到旧排列
            period_columns = [col for col in fa_df.columns[2:] if str(col).isdigit()]
            latest_col = period_columns[0] if period_columns else fa_df.columns[-1]
            for _, row in fa_df.iterrows():
                fin_metrics[str(row["指标"])] = _safe_float(row[latest_col])
            logger.info("从 Sina 获取 %s 财务指标成功: %d 项", normalized["pure"], len(fin_metrics))
    except Exception as exc:
        logger.warning("获取 Sina 财务摘要失败 %s: %s", normalized["pure"], exc)

    latest = {
        "股票代码": normalized["pure"],
        "股票简称": info_map.get("股票简称", ""),
        "行业": info_map.get("行业", ""),
        "总股本": _safe_float(info_map.get("总股本")),
        "流通股": _safe_float(info_map.get("流通股")),
        "总市值": _safe_float(info_map.get("总市值")),
        "流通市值": _safe_float(info_map.get("流通市值")),
        "上市时间": str(info_map.get("上市时间", "")),
        "公司名称": profile_map.get("org_name_cn") or profile_map.get("org_short_name_cn") or info_map.get("股票简称", ""),
        "英文名称": profile_map.get("org_name_en"),
        "主营业务": profile_map.get("main_operation_business"),
        "经营范围": profile_map.get("operating_scope"),
        "公司简介": profile_map.get("org_cn_introduction"),
        "法定代表人": profile_map.get("legal_representative"),
        "总经理": profile_map.get("general_manager"),
        "董事长": profile_map.get("chairman"),
        "员工人数": _safe_int(profile_map.get("staff_num")),
        "注册资本": _safe_float(profile_map.get("reg_asset")),
        "注册地址": profile_map.get("reg_address_cn"),
        "办公地址": profile_map.get("office_address_cn"),
        "电话": profile_map.get("telephone"),
        "邮箱": profile_map.get("email"),
        "官网": profile_map.get("org_website"),
        "实际控制人": profile_map.get("actual_controller"),
        "企业性质": profile_map.get("classi_name"),
        "所属地区": profile_map.get("provincial_name"),
        "上市日期": str(profile_map.get("listed_date", "")),
        "发行价格": _safe_float(profile_map.get("issue_price")),
        "发行数量": _safe_float(profile_map.get("actual_issue_vol")),
        "募集资金净额": _safe_float(profile_map.get("actual_rc_net_amt")),
        "发行后市盈率": _safe_float(profile_map.get("pe_after_issuing")),
        # 来自 Sina 的财务指标
        "营业总收入": fin_metrics.get("营业总收入"),
        "净利润": fin_metrics.get("净利润"),
        "毛利率": fin_metrics.get("毛利率"),
        "销售净利率": fin_metrics.get("销售净利率"),
        "净资产收益率(ROE)": fin_metrics.get("净资产收益率(ROE)"),
        "资产负债率": fin_metrics.get("资产负债率"),
        "经营现金流量净额": fin_metrics.get("经营现金流量净额"),
        "基本每股收益": fin_metrics.get("基本每股收益"),
        "每股净资产": fin_metrics.get("每股净资产"),
        "归母净利润": fin_metrics.get("归母净利润"),
        "总资产报酬率(ROA)": fin_metrics.get("总资产报酬率(ROA)"),
    }

    records = [{"item": key, "value": value} for key, value in latest.items() if value not in (None, "")]
    if not records:
        raise ValueError(f"财务/公司概况为空: {normalized['pure']}")

    return {
        "latest": json.loads(json.dumps(latest, ensure_ascii=False, default=str)),
        "records": json.loads(json.dumps(records, ensure_ascii=False, default=str)),
    }


def fetch_industry_snapshot(stock_code: str) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    spot_payload = _load_component_cache(normalized["pure"], "spot")
    financial_payload = _load_component_cache(normalized["pure"], "financial")
    web_payload = _load_component_cache(normalized["pure"], "web_search")
    spot = spot_payload.get("data", {}) if spot_payload.get("success") else {}
    financial = financial_payload.get("data", {}) if financial_payload.get("success") else {}
    latest = financial.get("latest", {})
    web_summary = web_payload.get("data", {}).get("summary", {}) if web_payload.get("success") else {}

    if not spot and not latest and not web_summary:
        raise ValueError(f"行业快照依赖行情/公司资料，但可用数据为空: {normalized['pure']}")

    return {
        "name": latest.get("行业") or spot.get("行业") or web_summary.get("company_name", ""),
        "code": normalized["full_code"],
        "company_name": latest.get("公司名称") or spot.get("名称") or web_summary.get("company_name", ""),
        "main_business": latest.get("主营业务") or web_summary.get("main_business"),
        "company_intro": latest.get("公司简介") or web_summary.get("notes"),
        "pe_dynamic": spot.get("市盈率-动态"),
        "pb": spot.get("市净率"),
        "turnover_rate": spot.get("换手率"),
        "total_market_value": spot.get("总市值") or web_summary.get("market_value_hint"),
        "circulating_market_value": spot.get("流通市值"),
        "actual_controller": latest.get("实际控制人"),
        "company_type": latest.get("企业性质"),
        "region": latest.get("所属地区"),
    }


def fetch_web_search_snapshot(stock_code: str) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    quote_url = f"{WEB_FALLBACK_URLS['eastmoney_quote']}{normalized['prefixed_code']}.html"
    xq_url = f"{WEB_FALLBACK_URLS['xueqiu_stock']}{normalized['xq_code']}"
    eastmoney_search = _safe_get_eastmoney_search(normalized)
    best_match = eastmoney_search.get("matches", [{}])[0] if eastmoney_search.get("matches") else {}

    records = [
        {
            "source": "eastmoney_quote_page",
            "url": quote_url,
            "description": "可用于补充个股行情页、公司简称、部分基础资料",
        },
        {
            "source": "xueqiu_stock_page",
            "url": xq_url,
            "description": "可用于补充公司概况、主营业务、管理层与市场关注点",
        },
        {
            "source": "eastmoney_search_api",
            "url": eastmoney_search.get("query_url"),
            "description": "自动搜索返回的候选证券信息，可辅助校验公司全称和市场类别",
            "matches": eastmoney_search.get("matches", []),
        },
    ]
    summary = {
        "fallback_enabled": True,
        "message": "当 AkShare 接口抓取失败时，可基于这些网页入口和搜索结果补充公司名称、市场类别、主营业务等公开信息。",
        "stock_code": normalized["full_code"],
        "company_name": best_match.get("name", ""),
        "market_type": best_match.get("market", ""),
        "market_value_hint": None,
        "main_business": None,
        "notes": "网页补充数据以公开页面为准，使用时需交叉验证。",
    }
    return {
        "records": records,
        "summary": summary,
    }


def _build_component_status(component_payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "success": bool(component_payload.get("success")),
        "used_cache": bool(component_payload.get("used_cache")),
        "generated_at": component_payload.get("generated_at", ""),
        "cache_path": component_payload.get("cache_path", ""),
        "error": component_payload.get("error", ""),
    }


def build_stock_data_bundle(stock_code: str, stock_name: str, force_refresh: bool = False,
                            progress: ProgressCallback = None) -> Dict[str, Any]:
    normalized = normalize_stock_code(stock_code)
    components = {
        "spot": _fetch_component_with_cache(stock_code, "spot", fetch_stock_spot, force_refresh, progress),
        "history": _fetch_component_with_cache(stock_code, "history", fetch_stock_history, force_refresh, progress),
        "financial": _fetch_component_with_cache(stock_code, "financial", fetch_financial_summary, force_refresh, progress),
        "industry": _fetch_component_with_cache(stock_code, "industry", fetch_industry_snapshot, force_refresh, progress),
        "web_search": _fetch_component_with_cache(stock_code, "web_search", fetch_web_search_snapshot, force_refresh, progress),
        # 公告与研报：写报告时能引用真实事件与机构观点
        "notices": _fetch_component_with_cache(stock_code, "notices", fetch_stock_notices, force_refresh, progress),
        "research": _fetch_component_with_cache(stock_code, "research", fetch_stock_research_reports, force_refresh, progress),
    }

    # 宏观与行业板块与个股无关，单独缓存，不随股票切换重复抓取
    _latest_profile = components["financial"]["data"].get("latest", {}) or {}
    # 行业字段：财务摘要 → 行情快照 → 巨潮概况（前两者在部分网络下为空）
    industry_name = _latest_profile.get("行业", "") or components["spot"]["data"].get("行业", "")
    industry_hints = " ".join(str(_latest_profile.get(key) or "") for key in
                              ("主营业务", "经营范围", "公司简介", "股票简称"))
    if not industry_name:
        try:
            cninfo = fetch_company_profile_cninfo(stock_code)
        except Exception as exc:
            logger.warning("巨潮概况不可用: %s", exc)
            cninfo = {}
        industry_name = cninfo.get("industry", "") or industry_name
        industry_hints = industry_hints + " " + " ".join(
            str(cninfo.get(key) or "") for key in ("main_business", "intro"))
    if progress:
        progress({"component": "macro", "state": "running"})
    try:
        macro_data = fetch_macro_snapshot(force=force_refresh)
    except Exception as exc:
        logger.warning("宏观快照不可用: %s", exc)
        macro_data = {"indicators": [], "available_count": 0, "failed": ["all"], "generated_at": ""}
    if progress:
        progress({"component": "macro", "state": "done" if macro_data.get("indicators") else "failed"})
        progress({"component": "industry_board", "state": "running"})
    try:
        board_data = fetch_industry_board_snapshot(industry_name, force=force_refresh, hints=industry_hints)
    except Exception as exc:
        logger.warning("行业板块快照不可用: %s", exc)
        board_data = {"boards": [], "matched": None, "top_gainers": [], "top_losers": [], "summary": {}, "generated_at": ""}
    if progress:
        progress({"component": "industry_board", "state": "done" if board_data.get("board_count") else "failed"})

    component_status = {name: _build_component_status(payload) for name, payload in components.items()}
    used_cache = any(status["used_cache"] for status in component_status.values())
    failed_components = [name for name, status in component_status.items() if not status["success"]]

    bundle = {
        "stock": {
            "stock_code": normalized["full_code"],
            "stock_name": stock_name,
            "pure_code": normalized["pure"],
            "market": normalized["market"],
        },
        "spot": components["spot"]["data"],
        "history": components["history"]["data"],
        "financial": components["financial"]["data"],
        "industry": components["industry"]["data"],
        "web_search": components["web_search"]["data"],
        "notices": components["notices"]["data"],
        "research": components["research"]["data"],
        "macro": macro_data,
        "industry_board": board_data,
        "source": "akshare",
        "generated_at": _now_str(),
        "cache_info": {
            "used_cache": used_cache,
            "cache_path": str(_bundle_cache_path(normalized["pure"])),
            "cache_ttl_minutes": CACHE_TTL_MINUTES,
            "components": component_status,
            "failed_components": failed_components,
        },
    }
    _save_json_cache(_bundle_cache_path(normalized["pure"]), bundle)
    return bundle


# ---------------------------------------------------------------------------
# Macro snapshot
# ---------------------------------------------------------------------------

def _macro_point(df, label: str, unit: str, kind: str = "yoy") -> Dict[str, Any]:
    """从「日期 / 今值 / 前值」表里取出最近一个有效观测。

    宏观接口的末尾几行经常是「已排期但未公布」（今值为 NaN），
    因此要倒着找第一个有数值的行，而不是直接取 tail(1)。
    """
    point: Dict[str, Any] = {"label": label, "value": None, "unit": unit,
                             "period": "", "previous": None, "direction": ""}
    try:
        if df is None or df.empty:
            return point
        columns = list(df.columns)
        if "今值" not in columns:
            return point
        date_col = "日期" if "日期" in columns else columns[0]
        for _, row in df.iloc[::-1].iterrows():
            value = _safe_float(row.get("今值"))
            if value is None:
                continue
            previous = _safe_float(row.get("前值"))
            raw_date = row.get(date_col)
            point["value"] = value
            point["previous"] = previous
            point["period"] = str(raw_date)[:10]
            if previous is not None:
                if value > previous:
                    point["direction"] = "较前值上升"
                elif value < previous:
                    point["direction"] = "较前值下降"
                else:
                    point["direction"] = "与前值持平"
            return point
    except Exception as exc:  # 单指标失败不应影响整份快照
        logger.warning("宏观指标解析失败 %s: %s", label, exc)
    return point


def _macro_lpr() -> Dict[str, Any]:
    point = {"label": "1 年期 LPR", "value": None, "unit": "%",
             "period": "", "previous": None, "direction": ""}
    try:
        df = ak.macro_china_lpr()
        if df is None or df.empty:
            return point
        last = df.iloc[-1]
        point["value"] = _safe_float(last.get("LPR1Y"))
        point["period"] = str(last.get("TRADE_DATE"))[:10]
        if len(df) >= 2:
            prev = _safe_float(df.iloc[-2].get("LPR1Y"))
            point["previous"] = prev
            if prev is not None and point["value"] is not None:
                point["direction"] = ("较上期下降" if point["value"] < prev
                                      else "较上期上升" if point["value"] > prev else "与上期持平")
    except Exception as exc:
        logger.warning("LPR 抓取失败: %s", exc)
    return point


def _macro_social_financing() -> Dict[str, Any]:
    """社会融资规模：按月更新，单位亿元，取最近两个月。"""
    point = {"label": "社会融资规模增量", "value": None, "unit": "亿元",
             "period": "", "previous": None, "direction": ""}
    try:
        df = ak.macro_china_shrzgm()
        if df is None or df.empty:
            return point
        last = df.iloc[-1]
        value = _safe_float(last.get("社会融资规模增量"))
        month = str(last.get("月份", ""))
        point["value"] = value
        point["period"] = f"{month[:4]}-{month[4:6]}" if len(month) >= 6 else month
        if len(df) >= 2:
            prev = _safe_float(df.iloc[-2].get("社会融资规模增量"))
            point["previous"] = prev
            if prev is not None and value is not None:
                point["direction"] = "较上月多增" if value > prev else "较上月少增" if value < prev else "与上月持平"
    except Exception as exc:
        logger.warning("社融抓取失败: %s", exc)
    return point


def fetch_macro_snapshot(force: bool = False) -> Dict[str, Any]:
    """中国宏观经济快照：GDP、CPI、PPI、制造业 PMI、M2、LPR、社融。"""
    cached = _load_json_cache(MACRO_CACHE_PATH)
    if not force and cached and _is_cache_valid(cached.get("generated_at", ""), MACRO_CACHE_TTL_MINUTES):
        return cached.get("data", {})

    indicators: List[Dict[str, Any]] = []
    fetchers = [
        ("GDP 同比增速", "%", lambda: ak.macro_china_gdp_yearly()),
        ("CPI 同比", "%", lambda: ak.macro_china_cpi_yearly()),
        ("PPI 同比", "%", lambda: ak.macro_china_ppi_yearly()),
        ("制造业 PMI", "", lambda: ak.macro_china_pmi_yearly()),
        ("M2 同比增速", "%", lambda: ak.macro_china_m2_yearly()),
        ("规模以上工业增加值同比", "%", lambda: ak.macro_china_industrial_production_yoy()),
        ("出口同比（美元计）", "%", lambda: ak.macro_china_exports_yoy()),
        ("进口同比（美元计）", "%", lambda: ak.macro_china_imports_yoy()),
    ]
    failed: List[str] = []
    for label, unit, fn in fetchers:
        try:
            indicators.append(_macro_point(fn(), label, unit))
        except Exception as exc:
            logger.warning("宏观指标 %s 抓取失败: %s", label, exc)
            failed.append(label)
            indicators.append({"label": label, "value": None, "unit": unit,
                               "period": "", "previous": None, "direction": ""})

    indicators.append(_macro_lpr())
    indicators.append(_macro_social_financing())

    available = [item for item in indicators if item.get("value") is not None]
    data = {
        "generated_at": _now_str(),
        "indicators": indicators,
        "available_count": len(available),
        "failed": failed,
        "source": "akshare 宏观接口（国家统计局 / 中国人民银行公布值）",
        "note": "宏观指标按官方发布节奏更新，最新一期可能晚于当前交易日。",
    }
    _save_json_cache(MACRO_CACHE_PATH, {"data": data, "generated_at": _now_str()})
    return data


# ---------------------------------------------------------------------------
# Industry board snapshot
# ---------------------------------------------------------------------------

def _match_industry_board(industry: str, board_names: List[str]) -> str:
    """把公司行业名映射到同花顺板块名。

    公司行业（如「电子元件」「小金属」）与板块名（如「半导体」「工业金属」）
    并不一一对应，这里按包含关系与关键词做宽松匹配，匹配不到就返回空。
    """
    if not industry:
        return ""
    text = str(industry).strip()
    for name in board_names:
        if text == name or text in name or name in text:
            return name
    synonyms = {
        "半导体": ("半导体", "集成电路", "芯片", "电子元件", "光学光电"),
        "白酒": ("白酒", "酒", "饮料"),
        "银行": ("银行",),
        "证券": ("证券", "券商", "多元金融"),
        "有色金属": ("有色", "小金属", "工业金属", "能源金属", "稀土"),
        "化工": ("化学", "化工", "化纤", "农药"),
        "医药": ("医药", "生物", "中药", "医疗"),
        "电力设备": ("电池", "光伏", "风电", "电网", "电源设备", "电机"),
        "汽车": ("汽车", "乘用车", "商用车", "汽车零部件"),
        "机械": ("机械", "专用设备", "通用设备", "自动化设备"),
        "计算机": ("软件", "计算机", "IT 服务", "IT服务"),
        "通信": ("通信", "通信设备", "通信服务"),
        "传媒": ("传媒", "游戏", "影视", "广告"),
        "食品饮料": ("食品", "饮料", "白酒", "调味"),
        "家电": ("家电", "白色家电", "黑色家电", "小家电"),
        "房地产": ("房地产", "地产"),
        "建筑": ("建筑", "装修", "工程"),
        "煤炭": ("煤炭",),
        "石油": ("石油", "油气", "炼化"),
        "钢铁": ("钢铁", "特钢"),
        "公用事业": ("电力", "燃气", "水务", "环保"),
    }
    for keyword, candidates in synonyms.items():
        if keyword in text or text in keyword:
            for name in board_names:
                if any(cand in name for cand in candidates):
                    return name
    return ""


# 公司名称/主营业务关键词 → 行业板块关键词。
# 有些标的的行业字段在数据源里为空（如 600183 生益科技），
# 只能靠主营业务关键词兜底，否则板块永远匹配不上。
NAME_HINTS = (
    ("覆铜板", ("元件",)), ("印制电路", ("元件",)), ("线路板", ("元件",)), ("PCB", ("元件",)),
    ("半导体", ("半导体",)), ("芯片", ("半导体",)), ("集成电路", ("半导体",)),
    ("锂电", ("电池",)), ("动力电池", ("电池",)), ("电池", ("电池",)), ("储能", ("电池",)),
    ("光伏", ("光伏设备",)), ("组件", ("光伏设备",)),
    ("白酒", ("白酒",)), ("酒业", ("白酒",)), ("啤酒", ("饮料制造",)),
    ("银行", ("银行",)), ("证券", ("证券",)), ("保险", ("保险",)),
    ("稀土", ("小金属",)), ("钨", ("小金属",)), ("钼", ("小金属",)), ("锂", ("能源金属",)),
    ("铜", ("工业金属",)), ("铝", ("工业金属",)), ("黄金", ("贵金属",)),
    ("煤", ("煤炭开采加工",)), ("石油", ("油气开采及服务",)), ("燃气", ("燃气",)),
    ("钢铁", ("钢铁",)), ("水泥", ("建筑材料",)), ("玻璃", ("建筑材料",)),
    ("医药", ("化学制药", "中药", "生物制品", "医疗器械")),
    ("乳业", ("饮料制造", "食品加工制造")), ("食品", ("食品加工制造",)),
    ("汽车", ("汽车整车", "汽车零部件")), ("重工", ("专用设备", "通用设备")),
    ("电气", ("电网设备", "其他电源设备")), ("电机", ("电机",)),
    ("通信", ("通信设备", "通信服务")), ("软件", ("软件开发",)), ("游戏", ("游戏",)),
    ("传媒", ("文化传媒",)), ("影视", ("影视院线",)), ("环保", ("环保设备", "环境治理")),
)


def _match_board_by_hints(text: str, board_names: List[str]) -> str:
    if not text:
        return ""
    for keyword, candidates in NAME_HINTS:
        if keyword in text:
            for name in board_names:
                if any(cand in name for cand in candidates):
                    return name
    return ""


def fetch_industry_board_snapshot(industry: str = "", force: bool = False,
                                  hints: str = "") -> Dict[str, Any]:
    """同花顺行业板块当日行情：全市场涨跌分布 + 目标行业排名 + 领涨/领跌板块。"""
    cached = _load_json_cache(INDUSTRY_BOARD_CACHE_PATH)
    if not force and cached and _is_cache_valid(cached.get("generated_at", ""), INDUSTRY_BOARD_CACHE_TTL_MINUTES):
        data = cached.get("data", {})
    else:
        data = {}
        try:
            df = ak.stock_board_industry_summary_ths()
            if df is not None and not df.empty:
                rows: List[Dict[str, Any]] = []
                for _, row in df.iterrows():
                    rows.append({
                        "name": str(row.get("板块", "")),
                        "change_pct": _safe_float(row.get("涨跌幅")),
                        "net_inflow": _safe_float(row.get("净流入")),
                        "up_count": _safe_float(row.get("上涨家数")),
                        "down_count": _safe_float(row.get("下跌家数")),
                        "leader": str(row.get("领涨股", "")),
                        "leader_change": _safe_float(row.get("领涨股-涨跌幅")),
                    })
                rows = [r for r in rows if r["name"] and r["change_pct"] is not None]
                rows.sort(key=lambda r: r["change_pct"], reverse=True)
                data = {
                    "generated_at": _now_str(),
                    "boards": rows,
                    "board_count": len(rows),
                    "source": "akshare 同花顺行业板块",
                }
                _save_json_cache(INDUSTRY_BOARD_CACHE_PATH, {"data": data, "generated_at": _now_str()})
        except Exception as exc:
            logger.warning("行业板块抓取失败: %s", exc)
            if cached:
                data = cached.get("data", {})

    boards = data.get("boards") or []
    if not boards:
        return {"generated_at": _now_str(), "boards": [], "matched": None,
                "top_gainers": [], "top_losers": [], "summary": {}, "source": ""}

    names = [b["name"] for b in boards]
    matched_name = (_match_industry_board(industry, names)
                    or _match_board_by_hints(industry + " " + hints, names))
    matched = next((b for b in boards if b["name"] == matched_name), None)
    rank = names.index(matched_name) + 1 if matched else None
    advancing = sum(1 for b in boards if (b["change_pct"] or 0) > 0)
    declining = sum(1 for b in boards if (b["change_pct"] or 0) < 0)
    average = round(sum(b["change_pct"] for b in boards) / len(boards), 2)

    return {
        "generated_at": data.get("generated_at", ""),
        "board_count": len(boards),
        # 行业字段缺失时也要留下线索，让提示词能明确说明"未匹配"而不是静默丢弃
        "matched_industry": industry or "（数据源未提供行业字段）",
        "matched": matched,
        "matched_rank": rank,
        "top_gainers": boards[:5],
        "top_losers": boards[-5:][::-1],
        "summary": {
            "advancing": advancing,
            "declining": declining,
            "flat": len(boards) - advancing - declining,
            "average_change_pct": average,
        },
        "source": data.get("source", ""),
    }


# ---------------------------------------------------------------------------
# News & research data
# ---------------------------------------------------------------------------

NEWS_CACHE_TTL_MINUTES = 15
NOTICE_CACHE_TTL_MINUTES = 60
RESEARCH_CACHE_TTL_MINUTES = 120


def _news_cache_path(pure_code: str, kind: str) -> Path:
    return CACHE_DIR / f"{pure_code}_{kind}.json"


def fetch_stock_notices(stock_code: str, days: int = 365) -> Dict[str, Any]:
    """公司公告列表，最近 days 天。"""
    normalized = normalize_stock_code(stock_code)
    cache_path = _news_cache_path(normalized["pure"], "notices")
    cached = _load_json_cache(cache_path)
    if cached and _is_cache_valid(cached.get("generated_at", ""), NOTICE_CACHE_TTL_MINUTES):
        return cached["data"]

    end = datetime.now()
    start = end - timedelta(days=days)
    try:
        df = ak.stock_individual_notice_report(
            security=normalized["pure"],
            symbol="全部",
            begin_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
        records = []
        if not df.empty:
            for _, row in df.iterrows():
                records.append({
                    "code": str(row.get("代码", "")),
                    "name": str(row.get("名称", "")),
                    "title": str(row.get("公告标题", "")),
                    "type": str(row.get("公告类型", "")),
                    "date": str(row.get("公告日期", "")),
                    "url": str(row.get("网址", "")),
                })
        data = {"records": records, "generated_at": _now_str()}
        _save_json_cache(cache_path, {"data": data, "generated_at": _now_str()})
        return data
    except Exception as exc:
        logger.warning("公告抓取失败 %s: %s", normalized["pure"], exc)
        if cached:
            return cached.get("data", {"records": [], "generated_at": ""})
        return {"records": [], "generated_at": ""}


def fetch_stock_research_reports(stock_code: str) -> Dict[str, Any]:
    """券商研报列表（东方财富）。"""
    normalized = normalize_stock_code(stock_code)
    cache_path = _news_cache_path(normalized["pure"], "research")
    cached = _load_json_cache(cache_path)
    if cached and _is_cache_valid(cached.get("generated_at", ""), RESEARCH_CACHE_TTL_MINUTES):
        return cached["data"]

    try:
        df = ak.stock_research_report_em(symbol=normalized["pure"])
        records = []
        if not df.empty:
            # 前端支持翻页，这里保留全部研报（东方财富单只股票通常几十到数百篇）
            for _, row in df.head(500).iterrows():
                records.append({
                    "date": str(row.get("日期", "")),
                    "title": str(row.get("报告名称", "")),
                    "institution": str(row.get("机构", "")),
                    "rating": str(row.get("东财评级", "")),
                    "eps_2026": _safe_float(row.get("2026-盈利预测-收益")),
                    "pe_2026": _safe_float(row.get("2026-盈利预测-市盈率")),
                    "eps_2027": _safe_float(row.get("2027-盈利预测-收益")),
                    "url": str(row.get("报告PDF链接", "")),
                })
        # Rating summary for the last 30 entries
        recent = df.head(30) if not df.empty else df
        rating_counts: Dict[str, int] = {}
        for r in (str(v) for v in recent.get("东财评级", [])):
            if r and r.strip():
                rating_counts[r] = rating_counts.get(r, 0) + 1
        data = {
            "records": records,
            "rating_summary": rating_counts,
            "total": len(df) if not df.empty else 0,
            "generated_at": _now_str(),
        }
        _save_json_cache(cache_path, {"data": data, "generated_at": _now_str()})
        return data
    except Exception as exc:
        logger.warning("券商研报抓取失败 %s: %s", normalized["pure"], exc)
        if cached:
            return cached.get("data", {"records": [], "rating_summary": {}, "total": 0, "generated_at": ""})
        return {"records": [], "rating_summary": {}, "total": 0, "generated_at": ""}


def fetch_stock_news(stock_name: str, stock_code: str) -> Dict[str, Any]:
    """市场新闻（东方财富），以公司名称为关键词。"""
    normalized = normalize_stock_code(stock_code)
    cache_path = _news_cache_path(normalized["pure"], "news")
    cached = _load_json_cache(cache_path)
    if cached and _is_cache_valid(cached.get("generated_at", ""), NEWS_CACHE_TTL_MINUTES):
        return cached["data"]

    try:
        df = ak.stock_news_em(symbol=stock_name)
        records = []
        if not df.empty:
            for _, row in df.iterrows():
                records.append({
                    "title": str(row.get("新闻标题", "")),
                    "summary": str(row.get("新闻内容", ""))[:300],
                    "time": str(row.get("发布时间", "")),
                    "source": str(row.get("文章来源", "")),
                    "url": str(row.get("新闻链接", "")),
                })
        data = {"records": records, "generated_at": _now_str()}
        _save_json_cache(cache_path, {"data": data, "generated_at": _now_str()})
        return data
    except Exception as exc:
        logger.warning("新闻抓取失败 %s: %s", stock_name, exc)
        if cached:
            return cached.get("data", {"records": [], "generated_at": ""})
        return {"records": [], "generated_at": ""}


# ---------------------------------------------------------------------------
# Financial timeline & health metrics
# ---------------------------------------------------------------------------

FINANCIAL_CACHE_TTL_MINUTES = 360
MACRO_CACHE_TTL_MINUTES = 720       # 宏观按月/季发布，6 小时足够
INDUSTRY_BOARD_CACHE_TTL_MINUTES = 30  # 板块行情随交易日变化，与行情同频
MACRO_CACHE_PATH = CACHE_DIR / "_macro_snapshot.json"
INDUSTRY_BOARD_CACHE_PATH = CACHE_DIR / "_industry_board.json"

# 展示用指标：名称 -> (分组, 是否百分比, 越大越好)
FINANCIAL_METRICS = {
    "营业总收入": ("成长", False, True),
    "归母净利润": ("成长", False, True),
    "营业总收入增长率": ("成长", True, True),
    "归属母公司净利润增长率": ("成长", True, True),
    "毛利率": ("盈利", True, True),
    "销售净利率": ("盈利", True, True),
    "净资产收益率(ROE)": ("盈利", True, True),
    "总资产报酬率(ROA)": ("盈利", True, True),
    "应收账款周转率": ("运营", False, True),
    "存货周转率": ("运营", False, True),
    "总资产周转率": ("运营", False, True),
    "资产负债率": ("偿债", True, False),
    "流动比率": ("偿债", False, True),
    "速动比率": ("偿债", False, True),
    "经营现金流量净额": ("现金流", False, True),
    "经营性现金净流量/营业总收入": ("现金流", True, True),
    "经营活动净现金/归属母公司的净利润": ("现金流", False, True),
}

# 五年维度打分所用的主指标
DIMENSION_METRICS = {
    "成长能力": ["营业总收入增长率", "归属母公司净利润增长率"],
    "盈利能力": ["毛利率", "销售净利率", "净资产收益率(ROE)"],
    "营运效率": ["应收账款周转率", "存货周转率", "总资产周转率"],
    "偿债能力": ["资产负债率", "流动比率"],
    "现金流质量": ["经营性现金净流量/营业总收入", "经营活动净现金/归属母公司的净利润"],
}


def _financial_cache_path(pure_code: str) -> Path:
    return CACHE_DIR / f"{pure_code}_financial_timeline.json"


def fetch_financial_timeline(stock_code: str, periods: int = 12, force: bool = False) -> Dict[str, Any]:
    """返回最近若干报告期的财务指标序列，按时间正序排列。"""
    normalized = normalize_stock_code(stock_code)
    cache_path = _financial_cache_path(normalized["pure"])
    cached = _load_json_cache(cache_path)
    if not force and cached:
        try:
            created = datetime.strptime(cached.get("generated_at", ""), "%Y-%m-%d %H:%M:%S")
            if datetime.now() - created <= timedelta(minutes=FINANCIAL_CACHE_TTL_MINUTES):
                data = cached.get("data") or {}
                if data.get("periods"):
                    return data
        except Exception:
            pass

    try:
        df = ak.stock_financial_abstract(symbol=normalized["pure"])
        if df.empty or "指标" not in df.columns:
            raise ValueError("财务摘要为空")

        period_columns = [str(col) for col in df.columns[2:] if str(col).isdigit()]
        period_columns = sorted(period_columns, reverse=True)[:periods]
        period_columns.reverse()  # 时间正序

        timeline: Dict[str, Dict[str, Any]] = {period: {} for period in period_columns}
        for _, row in df.iterrows():
            metric = str(row["指标"])
            if metric not in FINANCIAL_METRICS:
                continue
            for period in period_columns:
                if period in df.columns:
                    timeline[period][metric] = _safe_float(row[period])

        records = []
        for period in period_columns:
            label = f"{period[:4]}-{period[4:6]}" if len(period) == 8 else period
            records.append({"period": period, "label": label, "metrics": timeline[period]})

        latest_period = records[-1]["period"] if records else ""
        data = {
            "stock_code": normalized["full_code"],
            "periods": records,
            "latest_period": latest_period,
            "metric_meta": {
                name: {"group": meta[0], "percent": meta[1], "higher_better": meta[2]}
                for name, meta in FINANCIAL_METRICS.items()
            },
            "dimension_metrics": DIMENSION_METRICS,
            "generated_at": _now_str(),
            "source": "akshare.stock_financial_abstract",
        }
        _save_json_cache(cache_path, {"data": data, "generated_at": _now_str()})
        return data
    except Exception as exc:
        logger.warning("财务时间序列抓取失败 %s: %s", normalized["pure"], exc)
        if cached and cached.get("data"):
            return cached["data"]
        return {
            "stock_code": normalized["full_code"],
            "periods": [],
            "latest_period": "",
            "metric_meta": {},
            "dimension_metrics": DIMENSION_METRICS,
            "generated_at": "",
            "source": "akshare.stock_financial_abstract",
        }
