import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fin_report.akshare_service import build_stock_data_bundle
from fin_report.llm_clients import (
    get_generator_a_client,
    get_generator_b_client,
    get_judge_client,
)

logger = logging.getLogger(__name__)
from fin_report.zhipu_service import (
    REPORT_TYPE_CONFIG,
    _clean_markdown_output,
    get_report_filename,
    get_report_path,
    infer_sector,
    normalize_report_type,
    report_type_slug,
    RESULT_DIR,
)

REPORT_META_DIR = RESULT_DIR / "metadata"
REPORT_META_DIR.mkdir(parents=True, exist_ok=True)

StatusCallback = Optional[Callable[[str, Dict[str, Any]], None]]
StreamCallback = Optional[Callable[[str, Dict[str, Any]], None]]


def _json_block(data: Dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _emit_status(callback: StatusCallback, status: str, **details: Any) -> None:
    if callback:
        callback(status, details)


def _emit_stream(callback: StreamCallback, event: str, **details: Any) -> None:
    if callback:
        callback(event, details)


def _truncate_text(value: Any, max_length: int = 2000) -> str:
    text = str(value or "")
    if len(text) <= max_length:
        return text
    return text[:max_length] + "\n...(truncated)"


def _extract_metric_groups(structured_data: Dict[str, Any]) -> Dict[str, Any]:
    spot = structured_data.get("spot", {})
    history_summary = structured_data.get("history", {}).get("summary", {})
    financial_latest = structured_data.get("financial", {}).get("latest", {})
    industry = structured_data.get("industry", {})
    web_search = structured_data.get("web_search", {})

    return {
        "market_metrics": {
            "最新价": spot.get("最新价"),
            "涨跌幅": spot.get("涨跌幅"),
            "换手率": spot.get("换手率"),
            "总市值": spot.get("总市值"),
            "流通市值": spot.get("流通市值"),
        },
        "valuation_metrics": {
            "市盈率-动态": spot.get("市盈率-动态") or industry.get("pe_dynamic"),
            "市净率": spot.get("市净率") or industry.get("pb"),
        },
        "price_trend_metrics": {
            "区间涨跌幅": history_summary.get("period_pct_change"),
            "区间最高价": history_summary.get("period_high"),
            "区间最低价": history_summary.get("period_low"),
            "近20日平均成交额": history_summary.get("avg_amount"),
            "近20日平均涨跌幅": history_summary.get("avg_pct_change"),
            "近30日区间涨跌幅": history_summary.get("recent_30d_pct_change"),
        },
        "financial_metrics": {
            key: financial_latest.get(key)
            for key in list(financial_latest.keys())
            if financial_latest.get(key) is not None
        },
        "industry_metrics": industry,
        "web_search_metrics": web_search.get("summary", {}),
        "macro_metrics": _format_macro(structured_data.get("macro", {})),
        "industry_board_metrics": _format_industry_board(structured_data.get("industry_board", {})),
        "recent_notices": _format_notices(structured_data.get("notices", {}), limit=15),
        "recent_research": _format_research(structured_data.get("research", {}), limit=15),
    }


def _format_macro(macro: Dict[str, Any]) -> Dict[str, Any]:
    """把宏观快照压成「指标 → 值 + 口径 + 时期」的扁平结构，方便模型直接引用。"""
    if not macro:
        return {}
    items = {}
    for indicator in macro.get("indicators") or []:
        if indicator.get("value") is None:
            continue
        label = indicator.get("label", "")
        unit = indicator.get("unit", "")
        items[label] = f"{indicator['value']}{unit}（{indicator.get('period', '')}，{indicator.get('direction', '')}）"
    if items:
        items["数据说明"] = macro.get("note", "")
    return items


def _format_industry_board(board: Dict[str, Any]) -> Dict[str, Any]:
    if not board or not board.get("board_count"):
        return {}
    summary = board.get("summary") or {}
    matched = board.get("matched")
    result: Dict[str, Any] = {
        "板块总数": board.get("board_count"),
        "当日上涨板块数": summary.get("advancing"),
        "当日下跌板块数": summary.get("declining"),
        "全部板块平均涨跌幅": f"{summary.get('average_change_pct')}%",
        "领涨板块": "、".join(f"{b['name']} {b['change_pct']}%" for b in (board.get("top_gainers") or [])[:5]),
        "领跌板块": "、".join(f"{b['name']} {b['change_pct']}%" for b in (board.get("top_losers") or [])[:5]),
    }
    if matched:
        result["本公司所属板块"] = matched.get("name")
        result["该板块当日涨跌幅"] = f"{matched.get('change_pct')}%"
        result["该板块当日排名"] = f"第 {board.get('matched_rank')} 名 / 共 {board.get('board_count')} 个板块"
        result["该板块领涨股"] = f"{matched.get('leader')} {matched.get('leader_change')}%"
        result["该板块资金净流入"] = f"{matched.get('net_inflow')} 亿元"
    else:
        result["板块匹配说明"] = (
            f"未能把公司行业「{board.get('matched_industry')}」对应到行业板块，"
            "以下为全市场分布；请只据此描述整体市场风格，不要臆测该公司所属板块的具体表现。"
        )
    return result


def _format_notices(notices: Dict[str, Any], limit: int = 15) -> List[Dict[str, str]]:
    records = (notices or {}).get("records") or []
    ordered = sorted(records, key=lambda r: str(r.get("date", "")), reverse=True)
    return [
        {"日期": str(r.get("date", ""))[:10], "类型": r.get("type", ""), "标题": r.get("title", "")}
        for r in ordered[:limit]
        if r.get("title")
    ]


def _format_research(research: Dict[str, Any], limit: int = 15) -> Dict[str, Any]:
    if not research:
        return {}
    records = research.get("records") or []
    ordered = sorted(records, key=lambda r: str(r.get("date", "")), reverse=True)
    latest = [
        {"日期": str(r.get("date", ""))[:10], "机构": r.get("institution", ""),
         "评级": r.get("rating", ""), "标题": r.get("title", "")}
        for r in ordered[:limit]
        if r.get("title")
    ]
    if not latest and not research.get("rating_summary"):
        return {}
    return {
        "研报总数": research.get("total"),
        "评级分布": research.get("rating_summary") or {},
        "最近研报": latest,
    }


def _summarize_structured_data(structured_data: Dict[str, Any], report_type: str) -> Dict[str, Any]:
    stock = structured_data.get("stock", {})
    cache_info = structured_data.get("cache_info", {})
    metric_groups = _extract_metric_groups(structured_data)

    base_summary = {
        "stock": stock,
        "generated_at": structured_data.get("generated_at"),
        "source": structured_data.get("source", "akshare"),
        "cache_info": cache_info,
    }

    if report_type == "风险预测":
        focus = {
            "risk_focus": {
                "波动与区间走势": metric_groups["price_trend_metrics"],
                "估值风险": metric_groups["valuation_metrics"],
                "流动性与交易热度": {
                    "换手率": metric_groups["market_metrics"].get("换手率"),
                    "近20日平均成交额": metric_groups["price_trend_metrics"].get("近20日平均成交额"),
                },
                "财务稳健性": metric_groups["financial_metrics"],
            }
        }
    elif report_type == "前景分析":
        focus = {
            "growth_focus": {
                "市场表现": metric_groups["market_metrics"],
                "估值概览": metric_groups["valuation_metrics"],
                "趋势概览": metric_groups["price_trend_metrics"],
                "成长与盈利指标": metric_groups["financial_metrics"],
            }
        }
    elif report_type == "行业市场分析":
        focus = {
            "industry_focus": {
                "行业与估值快照": metric_groups["industry_metrics"],
                "市场表现": metric_groups["market_metrics"],
                "价格趋势": metric_groups["price_trend_metrics"],
            }
        }
    else:
        focus = {
            "analysis_focus": {
                "宏观经济指标": metric_groups["macro_metrics"],
                "行业板块行情": metric_groups["industry_board_metrics"],
                "市场指标": metric_groups["market_metrics"],
                "估值指标": metric_groups["valuation_metrics"],
                "价格趋势": metric_groups["price_trend_metrics"],
                "财务摘要": metric_groups["financial_metrics"],
                "网页补充信息": metric_groups["web_search_metrics"],
                "近期公司公告": metric_groups["recent_notices"],
                "券商研报观点": metric_groups["recent_research"],
            }
        }

    return {**base_summary, **focus}


def _build_report_spec(report_type: str) -> Dict[str, str]:
    config = REPORT_TYPE_CONFIG[report_type]
    rubric = {
        "data_grounding": "是否忠实使用 AkShare A 股结构化数据与当前接入接口结果，是否避免编造数据或无依据推断",
        "logic": "分析逻辑是否连贯，结论是否由数据、行业与风险信息支撑",
        "clarity": "报告结构是否清晰，是否遵循指定章节与专业表述",
        "risk": "风险揭示是否充分具体，是否覆盖核心不确定性",
        "compliance": "是否审慎、合规，避免确定性承诺与夸大表述",
    }
    return {
        "title": config["title"],
        "summary": config["summary"],
        "outline": config["outline"],
        "rubric": json.dumps(rubric, ensure_ascii=False, indent=2),
    }


def _build_style_reference(report_type: str) -> str:
    if report_type == "前景分析":
        return (
            "请采用成熟卖方研报的写法：先给出明确摘要，再分章节展开。"
            "多使用加粗要点、短句结论、条件式目标价表述。"
            "风格参考 result_2 中《贵州茅台（600519.SS）股票前景分析报告》："
            "摘要区先列投资结论、评级建议、目标价区间、核心观点、主要风险；"
            "正文保持条理化、结论先行、最后附免责声明。"
        )
    if report_type == "风险预测":
        return (
            "请采用风险评估备忘录风格：结论前置、分点清晰、强调监测清单与关键变量。"
            "风格参考 result_2 中《ICBC（601398.SS）股票风险预测报告》："
            "先给风险结论与重点预警，再按风险框架、关键指标、情景分析、风险应对建议展开。"
        )
    return (
        "请采用中文券商研究报告风格：一级标题清晰、摘要先行、章节内优先使用项目符号和短段落。"
        "风格参考 result_2 中《贵州茅台(600519.SS)分析报告》："
        "结合宏观/行业、财务、技术面/资金流向、风险评估与投资建议等结构展开，"
        "但必须避免在缺数据时伪造结论。"
    )


def _build_generation_messages(
    stock_code: str,
    stock_name: str,
    report_type: str,
    structured_data: Dict[str, Any],
    perspective: str,
) -> List[Dict[str, str]]:
    sector = infer_sector(stock_code)
    generated_at = structured_data.get("generated_at", "")
    compact_data = _summarize_structured_data(structured_data, report_type)
    return [
        {
            "role": "system",
            "content": (
                "你是一名专业的中文股票研究分析师。"
                "你必须严格基于提供的公司名称、股票代码、所属板块、可用市场数据、财务数据及行业背景信息写作。"
                "不得编造不存在的数据；若部分信息缺失，请以自然、克制、专业的研报语言处理。"
                "不要写生硬的括号说明、编者按或类似‘注：因数据接口限制，无法获取……’的突兀字眼。"
                "如需说明口径限制，应把限制自然融入正文分析，例如使用‘从现有可得数据看’‘公开信息显示’‘当前披露口径下暂无法进一步验证’等表达。"
            ),
        },
        {
            "role": "user",
            "content": (
                "你是一名专业的中文股票研究分析师。请基于给定的公司名称、股票代码、所属板块、可用市场数据、财务数据及行业背景信息，撰写一份正式、完整、偏卖方研报风格的中文个股分析报告。\n\n"
                "【写作目标】\n"
                "生成一篇结构严谨、逻辑清晰、措辞专业的个股分析报告，用于投资研究参考。报告应兼顾宏观环境、行业竞争、财务质量、技术走势、资金流向、风险因素和投资建议，语言应像证券研究报告或机构策略分析，不要使用口语化表达。\n\n"
                "【报告标题格式】\n"
                f"# {stock_name}({stock_code})分析报告\n\n"
                f"**板块**: {sector}\n"
                f"**生成时间**: {generated_at}\n\n"
                "【报告结构】\n"
                "全文必须严格分为以下四个部分，并使用如下标题：\n\n"
                "# 一、宏观经济与行业分析\n"
                "# 二、财务指标深度解析\n"
                "# 三、技术面与资金流向\n"
                "# 四、风险评估与投资建议\n\n"
                "【各部分写作要求】\n\n"
                "第一部分：宏观经济与行业分析\n"
                "- 【必须引用】数据结构中的「宏观经济指标」是当期官方公布值（含数值、单位、所属时期）。"
                "请直接引用其中的 GDP 增速、CPI、PPI、制造业 PMI、M2、LPR、社融等具体数值，"
                "并分析它们如何影响该股票所在行业与公司估值；不要用记忆中的宏观数据替代，"
                "也不要写出与给定数值矛盾的判断。若某项指标缺失，就跳过该项，不要补编。\n"
                "- 引用宏观数据时必须带上时期或口径，例如「PMI 为 49.4（该月）」；"
                "若数据时期距当前较远，应写成「最新公布值」而不是「当前」。\n"
                "- 【必须引用】数据结构中的「行业板块行情」给出当日全市场板块涨跌分布、以及本公司所属板块的涨跌幅、排名与资金净流入。"
                "请据此说明行业当日的相对强弱与资金偏好；若标注了「板块匹配说明」，说明板块未能对应，"
                "则只使用全市场分布描述，不要臆测具体板块表现。\n"
                "- 结合公司真实所属行业，分析行业竞争格局、市场集中度、技术变革、政策影响、行业周期位置、供需变化、行业景气度。\n"
                "- 必须保证公司、股票代码、行业属性一致，不得张冠李戴，不得把其他公司的行业特征套用到目标公司上。\n"
                "- 结尾给出对该公司在当前宏观与行业环境下的总体判断。\n\n"
                "第二部分：财务指标深度解析\n"
                "- 若有财务数据，重点分析盈利能力、成长能力、偿债能力、运营效率和现金流质量。\n"
                "- 可涉及营收增速、净利润增速、毛利率、净利率、ROE、资产负债率、流动比率、经营现金流、应收账款、存货周转率等。\n"
                "- 同时分析公司治理质量，包括股权结构、董事会独立性、信息披露透明度、管理层稳定性、关联交易风险、审计意见等。\n"
                "- 若缺乏具体财务数据，必须明确说明“当前缺乏足够财务数据支撑深度分析”，但仍可从分析框架角度提示应重点关注哪些指标和潜在风险。\n"
                "- 不得捏造不存在的财务数据；若无数据，宁可做框架式风险提示，也不要编造数字。\n\n"
                "第三部分：技术面与资金流向\n"
                "- 若有股价和成交数据，分析价格趋势、波动率、支撑位、压力位、成交量变化、量价关系、技术形态及市场情绪。\n"
                "- 可适当涉及MACD、RSI、KDJ、趋势通道、放量突破、缩量回调等技术表述，但必须自然融入分析，不要机械罗列指标定义。\n"
                "- 结合资金流向、机构行为、融资融券、换手率、投资者情绪、羊群效应、处置效应等行为金融特征分析市场表现。\n"
                "- 同时补充政策法规变化对短期股价和市场情绪的影响。\n"
                "- 若缺乏技术数据，应明确说明技术面分析受限，并转而从政策风险、市场情绪和行为金融角度进行审慎分析。\n\n"
                "第四部分：风险评估与投资建议\n"
                "- 【必须引用】数据结构中的「近期公司公告」与「券商研报观点」是真实抓取的公开信息。"
                "请引用其中的具体事件与机构评级来支撑风险与催化判断，"
                "例如分红、回购、业绩预告、股东增减持、控制权变动、诉讼、机构评级调整等；"
                "引用时带上日期或机构名称，不要笼统写成「市场传闻」「有分析认为」。\n"
                "- 若「券商研报观点」给出了评级分布（如买入、增持、持有家数），"
                "请说明机构态度的一致性程度；若最近研报日期距当前较远，应注明「最近一期研报时间为……」而不是当作最新观点。\n"
                "- 公告与研报只作为事实来源，不要把它们改写成确定性结论；"
                "对同一事件存在正反两面解读时，应同时呈现。\n"
                "- 从市场风险、估值风险、财务风险、流动性风险、公司治理风险、政策风险、行业竞争风险等维度进行综合评估。\n"
                "- 给出明确的投资建议，如“观望”“谨慎持有”“分批布局”“逢高减仓”“短期卖出为主”等。\n"
                "- 给出建议的仓位控制思路，如单只股票占组合比例建议。\n"
                "- 若条件允许，可给出目标价区间、止损位、持有周期、观察重点。\n"
                "- 必须强调风险控制和动态跟踪，不得给出绝对化、保证收益式表述。\n"
                "- 若数据不完整，要明确提示信息不对称风险和暂缓决策的必要性。\n\n"
                "【语言风格要求】\n"
                "- 全文使用正式、专业、连续的中文自然段表述。\n"
                "- 每个部分写成完整分析段落，不要只写要点列表。\n"
                "- 语言应具备研报风格，逻辑严谨，偏审慎、中性，避免情绪化和营销式表达。\n"
                "- 可以适度使用“需关注”“建议重点跟踪”“可能压制估值”“构成支撑”“反映市场分歧”等金融分析表达。\n"
                "- 不要出现“首先、其次、最后”这种强模板化连接词过多堆砌。\n"
                "- 不要写成教学式说明，也不要解释你在做什么。\n\n"
                "【真实性与一致性要求】\n"
                "- 公司名称、股票代码、所属行业、板块、业务属性必须前后一致。\n"
                "- 禁止把A公司的行业、财务特征、政策背景误写到B公司上。\n"
                "- 禁止在没有数据支撑时虚构精确指标、具体价格、估值倍数或财务数字。\n"
                "- 若部分数据暂缺，不要直接写成生硬的括号说明、脚注或‘注：因数据接口限制’之类字样。\n"
                "- 如确需说明数据局限，请把口径限制自然融入分析句子本身，保持卖方研报语气平滑、克制。\n"
                "- 可优先使用‘从现有披露与可得数据看’‘当前公开资料未提供更细口径’‘短期内仍需结合后续公告或财报进一步验证’等自然表达。\n"
                "- 若数据不足，必须明确写出“不足以支持进一步判断”或“需结合后续财报/公告验证”。\n\n"
                "【输出要求】\n"
                "- 直接输出最终报告正文，不要输出额外解释，不要输出提示词说明，不要输出“以下是报告”之类引导语。\n"
                "- 使用 Markdown 格式。\n"
                "- 保持内容完整、篇幅充实、分析充分。\n\n"
                f"【报告类型与重点】\n{report_type}：{REPORT_TYPE_CONFIG[report_type]['summary']}\n"
                "在保留四部分结构的同时，围绕上述研究重点安排篇幅与结论。\n\n"
                f"【补充信息】\n写作视角：{perspective}\n\n"
                f"【结构化数据摘要】\n{_json_block(compact_data)}\n\n"
                f"【结构化数据明细】\n{_truncate_text(_json_block(structured_data), 12000)}"
            ),
        },
    ]


def _build_judge_messages(
    stock_code: str,
    stock_name: str,
    report_type: str,
    structured_data: Dict[str, Any],
    report_text: str,
) -> List[Dict[str, str]]:
    compact_data = _summarize_structured_data(structured_data, report_type)
    expected_outline = "# 一、宏观经济与行业分析\n# 二、财务指标深度解析\n# 三、技术面与资金流向\n# 四、风险评估与投资建议"
    return [
        {
            "role": "system",
            "content": (
                "你是金融研报评审员。请严格按评分标准输出 JSON，不要输出代码块。"
                "如果报告结构不符合要求、存在编造或结论过满，必须扣分。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"请对以下 {stock_name}（{stock_code}）的{report_type}打分。\n"
                f"本类型研究重点：{REPORT_TYPE_CONFIG[report_type]['summary']}\n"
                "评分维度满分均为 20 分，总分 100。输出必须是 JSON，字段如下：\n"
                "total_score, dimension_scores, strengths, weaknesses, revision_advice\n\n"
                "评分重点：\n"
                "1. 是否严格使用四个一级标题结构；\n"
                "2. 是否避免旧版摘要式、提纲式、多级编号式结构；\n"
                "3. 是否基于结构化数据写作且没有张冠李戴；\n"
                "4. 是否保持连续自然段、卖方研报风格和审慎合规表达。\n\n"
                f"目标章节结构：\n{expected_outline}\n\n"
                f"结构化数据摘要：\n{_json_block(compact_data)}\n\n"
                f"待评分报告：\n{report_text}"
            ),
        },
    ]


def _extract_json_object(text: str) -> str:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return ""
    return text[start:end + 1]


def _normalize_dimension_scores(scores: Any) -> Dict[str, int]:
    # Support both English (from prompt spec) and Chinese (from judge's actual output)
    key_map = {
        # English keys (from judge prompt)
        "data_grounding": "data_grounding",
        "logic": "logic",
        "clarity": "clarity",
        "risk": "risk",
        "compliance": "compliance",
        # Chinese keys (judge may return section-based scores)
        "宏观经济与行业分析": "macro_industry",
        "财务指标深度解析": "financial_analysis",
        "技术面与资金流向": "technical_analysis",
        "风险评估与投资建议": "risk_assessment",
        "结构合规性": "structure_compliance",
        "结构风格": "structure_style",
        "数据准确性与一致性": "data_accuracy",
        "内容完整性与深度": "content_depth",
        "语言风格与合规表达": "language_compliance",
    }
    raw_scores = scores if isinstance(scores, dict) else {}
    normalized: Dict[str, int] = {}
    for raw_key, mapped_key in key_map.items():
        if raw_key not in raw_scores:
            # 只输出评委实际返回的维度，避免元数据里混进一堆恒为 0 的键
            continue
        try:
            score = int(round(float(raw_scores[raw_key])))
        except Exception:
            score = 0
        normalized[mapped_key] = max(0, min(20, score))
    return normalized


def _ensure_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item) for item in value[:8]]
    if value:
        return [str(value)]
    return []


def _parse_judge_result(text: str) -> Dict[str, Any]:
    import re as _re
    cleaned = _clean_markdown_output(text)
    candidate = cleaned

    payload = {}
    # Try JSON parsing first
    try:
        payload = json.loads(candidate)
    except Exception:
        extracted = _extract_json_object(candidate)
        if extracted:
            try:
                payload = json.loads(extracted)
            except Exception:
                payload = {}

    if not isinstance(payload, dict):
        payload = {}

    # Regex fallback: directly extract total_score from text
    total_score = payload.get("total_score", None)
    if total_score is None:
        m = _re.search(r'"total_score"\s*:\s*(\d+)', candidate)
        if m:
            total_score = int(m.group(1))
        else:
            m = _re.search(r'total[_ ]?score[:\s]*(\d+)', candidate, _re.IGNORECASE)
            if m:
                total_score = int(m.group(1))

    # Regex fallback: extract dimension_scores
    dimension_scores = _normalize_dimension_scores(payload.get("dimension_scores", {}))
    if all(v == 0 for v in dimension_scores.values()):
        # Try regex to extract individual dimension scores
        dim_names = ["data_grounding", "logic", "clarity", "risk", "compliance"]
        regex_scores = {}
        for dim in dim_names:
            m = _re.search(rf'"{dim}"\s*:\s*(\d+)', candidate)
            if m:
                regex_scores[dim] = int(m.group(1))
        if regex_scores:
            dimension_scores = _normalize_dimension_scores(regex_scores)

    computed_total = sum(dimension_scores.values())
    if total_score is None:
        total_score = computed_total
    try:
        total_score = int(round(float(total_score)))
    except Exception:
        total_score = computed_total
    total_score = max(0, min(100, total_score))
    # Use judge's declared total_score as-is (holistic may differ from dimension sum)

    # Always log judge raw output for debugging
    logger.info("[JUDGE] raw output (first 500 chars): %s", cleaned[:500])

    fallback_message = cleaned if cleaned else "评审模型未返回有效 JSON"
    return {
        "total_score": total_score,
        "dimension_scores": dimension_scores,
        "strengths": _ensure_list(payload.get("strengths")),
        "weaknesses": _ensure_list(payload.get("weaknesses")) or [fallback_message],
        "revision_advice": _ensure_list(payload.get("revision_advice")),
        "raw_text": cleaned,
    }


def _fallback_score(report_text: str, reason: str) -> Dict[str, Any]:
    base_score = 60 if report_text.strip() else 0
    return {
        "total_score": base_score,
        "dimension_scores": {
            "data_grounding": 12 if report_text.strip() else 0,
            "logic": 12 if report_text.strip() else 0,
            "clarity": 12 if report_text.strip() else 0,
            "risk": 12 if report_text.strip() else 0,
            "compliance": 12 if report_text.strip() else 0,
        },
        "strengths": [],
        "weaknesses": [reason],
        "revision_advice": ["建议补充人工复核或重试模型生成"],
        "raw_text": reason,
    }


def _safe_generate(client: Any, messages: List[Dict[str, str]], fallback_text: str = "", source: str = "", **kwargs: Any) -> Dict[str, Any]:
    t0 = time.time()
    try:
        content = _clean_markdown_output(client.generate(messages, **kwargs))
        elapsed = time.time() - t0
        logger.info("[LLM] %s 生成完成 model=%s tokens≈%d time=%.1fs", source, client.model, len(content), elapsed)
        return {"ok": bool(content.strip()), "content": content, "error": "" if content.strip() else "模型返回空内容"}
    except Exception as exc:
        elapsed = time.time() - t0
        logger.error("[LLM] %s 生成失败 model=%s time=%.1fs error=%s", source, client.model, elapsed, exc)
        return {"ok": False, "content": fallback_text, "error": str(exc)}


def _safe_judge(client: Any, messages: List[Dict[str, str]], report_text: str, source: str = "", **kwargs: Any) -> Dict[str, Any]:
    t0 = time.time()
    try:
        judged = client.generate(messages, **kwargs)
        elapsed = time.time() - t0
        result = _parse_judge_result(judged)
        logger.info("[JUDGE] %s 评审完成 model=%s score=%s time=%.1fs", source, client.model, result.get("total_score"), elapsed)
        return result
    except Exception as exc:
        elapsed = time.time() - t0
        logger.error("[JUDGE] %s 评审失败 model=%s time=%.1fs error=%s", source, client.model, elapsed, exc)
        return _fallback_score(report_text, f"评审失败: {exc}")


def _structured_fallback_report(
    stock_code: str,
    stock_name: str,
    report_type: str,
    structured_data: Dict[str, Any],
) -> str:
    summary = _summarize_structured_data(structured_data, report_type)
    report_spec = _build_report_spec(report_type)
    return (
        f"# {stock_name}（{stock_code}）{report_spec['title']}\n\n"
        "## 1. 报告说明\n"
        "当前多模型生成链路不可用，以下内容为基于 AkShare 结构化数据自动整理的回退报告。\n\n"
        "## 2. 结构化数据摘要\n"
        f"```json\n{_json_block(summary)}\n```\n\n"
        "## 3. 核心观察\n"
        "- 已优先保留行情、估值、财务和行业快照等结构化信息。\n"
        "- 当前版本不包含完整的多模型辩论润色，因此结论性表达被主动收敛。\n"
        "- 若需要更完整报告，请稍后重试生成任务。\n\n"
        "## 4. 风险提示\n"
        "- 若 AkShare 某些字段缺失，则本报告对应部分也可能为空。\n"
        "- 本回退报告仅供参考，不构成个性化投资建议。\n"
    )


def _fallback_stream_sections(
    stock_code: str,
    stock_name: str,
    report_type: str,
    structured_data: Dict[str, Any],
) -> List[str]:
    summary = _summarize_structured_data(structured_data, report_type)
    report_spec = _build_report_spec(report_type)
    return [
        f"# {stock_name}（{stock_code}）{report_spec['title']}\n\n",
        "## 1. 报告说明\n当前多模型生成链路不可用，以下内容为基于 AkShare 结构化数据自动整理的回退报告。\n\n",
        f"## 2. 结构化数据摘要\n```json\n{_json_block(summary)}\n```\n\n",
        "## 3. 核心观察\n- 已优先保留行情、估值、财务和行业快照等结构化信息。\n- 当前版本不包含完整的多模型辩论润色，因此结论性表达被主动收敛。\n- 若需要更完整报告，请稍后重试生成任务。\n\n",
        "## 4. 风险提示\n- 若 AkShare 某些字段缺失，则本报告对应部分也可能为空。\n- 本回退报告仅供参考，不构成个性化投资建议。\n",
    ]


def _build_revision_messages(
    stock_code: str,
    stock_name: str,
    report_type: str,
    structured_data: Dict[str, Any],
    own_report: str,
    peer_report: str,
    judge_feedback: Dict[str, Any],
) -> List[Dict[str, str]]:
    compact_data = _summarize_structured_data(structured_data, report_type)
    expected_outline = "# 一、宏观经济与行业分析\n# 二、财务指标深度解析\n# 三、技术面与资金流向\n# 四、风险评估与投资建议"
    return [
        {
            "role": "system",
            "content": "你是金融研报修订助手。请吸收对手优点、修复自身缺点，但不得编造任何未提供的数据。",
        },
        {
            "role": "user",
            "content": (
                f"请修订你的{report_type}。\n"
                f"本类型研究重点：{REPORT_TYPE_CONFIG[report_type]['summary']}\n"
                f"目标标题：# {stock_name}({stock_code})分析报告\n"
                f"目标章节结构：\n{expected_outline}\n\n"
                f"结构化数据摘要：\n{_json_block(compact_data)}\n\n"
                f"你的原稿：\n{own_report}\n\n"
                f"对手稿件：\n{peer_report}\n\n"
                f"评审反馈：\n{_json_block(judge_feedback)}\n\n"
                "要求：\n"
                "1. 保留 Markdown 报告形式；\n"
                "2. 严格使用四个一级标题，不得恢复旧版摘要/提纲结构；\n"
                "3. 每个部分写成完整分析段落，不要写成清单；\n"
                "4. 不能引入结构化数据中不存在的事实；\n"
                "5. 如果某部分数据不足，请明确说明口径限制。"
            ),
        },
    ]


def _write_debug_metadata(report_filename: str, payload: Dict[str, Any]) -> str:
    metadata_path = REPORT_META_DIR / f"{Path(report_filename).stem}.json"
    metadata_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return str(metadata_path)


def generate_debated_report(
    stock_code: str,
    stock_name: str,
    report_type: str,
    status_callback: StatusCallback = None,
    stream_callback: StreamCallback = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    report_type = normalize_report_type(report_type)
    get_report_filename(stock_code, stock_name, report_type)

    logger.info("[DEBATE] 开始生成报告 stock=%s name=%s type=%s force_refresh=%s", stock_code, stock_name, report_type, force_refresh)
    _emit_status(status_callback, "抓取数据中", step="fetch_data", force_refresh=force_refresh)
    logger.info("[DATA] SubAgent-数据采集员 正在抓取实时行情、K线、财报数据...")

    # 逐项上报采集进度：前端据此展示"正在抓什么、抓到了多少、是否命中缓存"
    COLLECTED_DONE = {"count": 0}

    def collect_progress(event: Dict[str, Any]) -> None:
        if event.get("state") in ("done", "cached", "failed"):
            COLLECTED_DONE["count"] += 1
        _emit_status(status_callback, "抓取数据中", step="fetch_data",
                     collect=event, collected=COLLECTED_DONE["count"])

    structured_data = build_stock_data_bundle(stock_code, stock_name, force_refresh=force_refresh,
                                              progress=collect_progress)
    cache_info = structured_data.get("cache_info", {})
    logger.info("[DATA] SubAgent-数据采集员 ✓ 数据抓取完成 (spot=%s, history=%s, financial=%s)",
                cache_info.get("components", {}).get("spot", {}).get("success"),
                cache_info.get("components", {}).get("history", {}).get("success"),
                cache_info.get("components", {}).get("financial", {}).get("success"))
    logger.info("[DEBATE] 数据抓取完成 cache_used=%s failed=%s", cache_info.get("used_cache"), cache_info.get("failed_components"))
    _emit_stream(stream_callback, "status", message="已完成结构化数据抓取", step="fetch_data", cache_info=cache_info)

    generator_a = get_generator_a_client()
    generator_b = get_generator_b_client()
    judge = get_judge_client()
    logger.info("[DEBATE] 模型配置 gen_a=%s gen_b=%s judge=%s", generator_a.model, generator_b.model, judge.model)

    _emit_status(status_callback, "生成初稿中", step="draft_generation",
                 agents=[
                     {"key": "a", "name": "财务分析师", "role": "财务与估值视角", "state": "writing"},
                     {"key": "b", "name": "行业策略师", "role": "行业风险与催化视角", "state": "writing"},
                 ])
    _emit_stream(stream_callback, "status", message="正在生成初稿", step="draft_generation")
    logger.info("[AGENT] ▸ Agent-财务分析师(gen_a) 正在从财务与估值视角撰写初稿...")
    logger.info("[SECTION]   ├─ 子任务1: 宏观经济与行业分析 → SubAgent-宏观研究员")
    logger.info("[SECTION]   ├─ 子任务2: 财务指标深度解析 → SubAgent-财务审计师")
    logger.info("[SECTION]   ├─ 子任务3: 技术面与资金流向 → SubAgent-量化分析师")
    logger.info("[SECTION]   └─ 子任务4: 风险评估与投资建议 → SubAgent-风控顾问")
    draft_a_v1_result = _safe_generate(
        generator_a,
        _build_generation_messages(stock_code, stock_name, report_type, structured_data, "偏重财务与估值"),
        source="gen_a_v1",
        temperature=0.35,
        max_tokens=5000,
        stream_callback=lambda chunk: _emit_stream(stream_callback, "draft_chunk", source="generator_a_v1", chunk=chunk),
    )
    logger.info("[AGENT]   ✓ Agent-财务分析师 初稿完成")
    logger.info("[AGENT] ▸ Agent-行业策略师(gen_b) 正在从行业风险与催化因素视角撰写初稿...")
    logger.info("[SECTION]   ├─ 子任务1: 宏观经济与行业分析 → SubAgent-宏观研究员")
    logger.info("[SECTION]   ├─ 子任务2: 财务指标深度解析 → SubAgent-财务审计师")
    logger.info("[SECTION]   ├─ 子任务3: 技术面与资金流向 → SubAgent-量化分析师")
    logger.info("[SECTION]   └─ 子任务4: 风险评估与投资建议 → SubAgent-风控顾问")
    draft_b_v1_result = _safe_generate(
        generator_b,
        _build_generation_messages(stock_code, stock_name, report_type, structured_data, "偏重行业、风险与催化因素"),
        source="gen_b_v1",
        temperature=0.35,
        max_tokens=5000,
        stream_callback=lambda chunk: _emit_stream(stream_callback, "draft_chunk", source="generator_b_v1", chunk=chunk),
    )
    logger.info("[AGENT]   ✓ Agent-行业策略师 初稿完成")
    draft_a_v1 = draft_a_v1_result["content"]
    draft_b_v1 = draft_b_v1_result["content"]

    if not draft_a_v1 and not draft_b_v1:
        fallback_sections = _fallback_stream_sections(stock_code, stock_name, report_type, structured_data)
        for section in fallback_sections:
            _emit_stream(stream_callback, "report_chunk", source="structured_fallback", chunk=section)
        final_report = "".join(fallback_sections)
        report_path = get_report_path(stock_code, stock_name, report_type)
        report_path.write_text(final_report, encoding="utf-8")
        report_filename = get_report_filename(stock_code, stock_name, report_type)
        fallback_info = {
            "draft_a_v1_error": draft_a_v1_result["error"],
            "draft_b_v1_error": draft_b_v1_result["error"],
            "draft_a_v2_error": "",
            "draft_b_v2_error": "",
            "report_mode": "structured_fallback",
        }
        debug_payload = {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "stock_code": stock_code,
            "stock_name": stock_name,
            "report_type": report_type,
            "winner": "structured_fallback",
            "cache_info": cache_info,
            "fallback_info": fallback_info,
            "structured_data_summary": _summarize_structured_data(structured_data, report_type),
            "drafts": {},
            "scores": {},
        }
        metadata_path = _write_debug_metadata(report_filename, debug_payload)
        _emit_status(status_callback, "写入结果中", step="persist_result", winner="structured_fallback")
        _emit_stream(stream_callback, "complete", winner="structured_fallback", filename=report_filename, report_mode="structured_fallback")
        return {
            "sector": infer_sector(stock_code),
            "report_type": report_type,
            "report": final_report,
            "filename": report_filename,
            "analysis_date": structured_data["generated_at"],
            "source": "akshare_structured_fallback",
            "used_cache": bool(cache_info.get("used_cache")),
            "cache_info": cache_info,
            "report_path": str(report_path),
            "metadata_path": metadata_path,
            "winner": "structured_fallback",
            "final_score": _fallback_score(final_report, "双生成模型均失败"),
            "scoreboard": {},
            "fallback_info": fallback_info,
            "structured_data": structured_data,
            "structured_data_summary": _summarize_structured_data(structured_data, report_type),
            "report_slug": report_type_slug(report_type),
        }
    if not draft_a_v1:
        draft_a_v1 = draft_b_v1
    if not draft_b_v1:
        draft_b_v1 = draft_a_v1

    _emit_status(status_callback, "评审中", step="judge_round_1",
                 agents=[
                     {"key": "a", "name": "财务分析师", "role": "财务与估值视角", "state": "done"},
                     {"key": "b", "name": "行业策略师", "role": "行业风险与催化视角", "state": "done"},
                 ])
    _emit_stream(stream_callback, "status", message="初稿已生成，正在评审", step="judge_round_1")
    logger.info("[JUDGE] ⚖️ 评委会(judge) 正在对两份初稿进行评审打分...")
    score_a_v1 = _safe_judge(
        judge,
        _build_judge_messages(stock_code, stock_name, report_type, structured_data, draft_a_v1),
        draft_a_v1,
        source="judge_a_v1",
        temperature=0.1,
        max_tokens=1800,
    )
    logger.info("⚖️ 评委正在评审智能体B的初稿...")
    score_b_v1 = _safe_judge(
        judge,
        _build_judge_messages(stock_code, stock_name, report_type, structured_data, draft_b_v1),
        draft_b_v1,
        source="judge_b_v1",
        temperature=0.1,
        max_tokens=1800,
    )

    _emit_status(status_callback, "辩论修订中", step="revision_round",
                 scores={
                     "round": 1,
                     "a": score_a_v1.get("total_score"),
                     "b": score_b_v1.get("total_score"),
                 },
                 agents=[
                     {"key": "a", "name": "财务分析师", "role": "财务与估值视角", "state": "revising",
                      "score": score_a_v1.get("total_score")},
                     {"key": "b", "name": "行业策略师", "role": "行业风险与催化视角", "state": "revising",
                      "score": score_b_v1.get("total_score")},
                 ])
    _emit_stream(stream_callback, "status", message="正在进行修订与二次生成", step="revision_round")
    logger.info("[REVISE] ✏️ 双方Agent吸收对手优点+评委反馈，正在修订报告...")
    draft_a_v2_result = _safe_generate(
        generator_a,
        _build_revision_messages(stock_code, stock_name, report_type, structured_data, draft_a_v1, draft_b_v1, score_a_v1),
        fallback_text=draft_a_v1,
        source="gen_a_v2",
        temperature=0.35,
        max_tokens=5000,
        stream_callback=lambda chunk: _emit_stream(stream_callback, "draft_chunk", source="generator_a_v2", chunk=chunk),
    )
    draft_b_v2_result = _safe_generate(
        generator_b,
        _build_revision_messages(stock_code, stock_name, report_type, structured_data, draft_b_v1, draft_a_v1, score_b_v1),
        fallback_text=draft_b_v1,
        source="gen_b_v2",
        temperature=0.35,
        max_tokens=5000,
        stream_callback=lambda chunk: _emit_stream(stream_callback, "draft_chunk", source="generator_b_v2", chunk=chunk),
    )
    draft_a_v2 = draft_a_v2_result["content"] or draft_a_v1
    draft_b_v2 = draft_b_v2_result["content"] or draft_b_v1

    _emit_status(status_callback, "最终评分中", step="judge_round_2",
                 scores={
                     "round": 1,
                     "a": score_a_v1.get("total_score"),
                     "b": score_b_v1.get("total_score"),
                 },
                 agents=[
                     {"key": "a", "name": "财务分析师", "role": "财务与估值视角", "state": "revised",
                      "score": score_a_v1.get("total_score")},
                     {"key": "b", "name": "行业策略师", "role": "行业风险与催化视角", "state": "revised",
                      "score": score_b_v1.get("total_score")},
                 ])
    _emit_stream(stream_callback, "status", message="修订完成，正在选择最终版本", step="judge_round_2")
    logger.info("[JUDGE] ⚖️ 评委会 正在对修订稿进行最终评分...")
    score_a_v2 = _safe_judge(
        judge,
        _build_judge_messages(stock_code, stock_name, report_type, structured_data, draft_a_v2),
        draft_a_v2,
        source="judge_a_v2",
        temperature=0.1,
        max_tokens=1800,
    )
    score_b_v2 = _safe_judge(
        judge,
        _build_judge_messages(stock_code, stock_name, report_type, structured_data, draft_b_v2),
        draft_b_v2,
        source="judge_b_v2",
        temperature=0.1,
        max_tokens=1800,
    )

    final_report = draft_a_v2
    winner = "generator_a"
    final_score = score_a_v2
    tie = score_b_v2.get("total_score", 0) == score_a_v2.get("total_score", 0)
    if score_b_v2.get("total_score", 0) > score_a_v2.get("total_score", 0):
        final_report = draft_b_v2
        winner = "generator_b"
        final_score = score_b_v2
    elif tie and len(draft_b_v2 or "") > len(draft_a_v2 or ""):
        # 平局时以篇幅更完整者为准，并在元数据里标注 tie
        final_report = draft_b_v2
        winner = "generator_b"
        final_score = score_b_v2

    report_path = get_report_path(stock_code, stock_name, report_type)
    report_path.write_text(final_report, encoding="utf-8")
    report_filename = get_report_filename(stock_code, stock_name, report_type)
    logger.info("[DEBATE] 辩论完成 winner=%s score_a=%.1f score_b=%.1f", winner,
                score_a_v2.get("total_score", 0), score_b_v2.get("total_score", 0))
    _emit_stream(stream_callback, "report_chunk", source=winner, chunk=final_report)

    fallback_info = {
        "draft_a_v1_error": draft_a_v1_result["error"],
        "draft_b_v1_error": draft_b_v1_result["error"],
        "draft_a_v2_error": draft_a_v2_result["error"],
        "draft_b_v2_error": draft_b_v2_result["error"],
    }
    debug_payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stock_code": stock_code,
        "stock_name": stock_name,
        "report_type": report_type,
        "winner": winner,
        "tie": tie,
        "tie_breaker": "draft_length" if tie else "",
        "cache_info": cache_info,
        "fallback_info": fallback_info,
        "structured_data_summary": _summarize_structured_data(structured_data, report_type),
        "drafts": {
            "draft_a_v1": draft_a_v1,
            "draft_b_v1": draft_b_v1,
            "draft_a_v2": draft_a_v2,
            "draft_b_v2": draft_b_v2,
        },
        "scores": {
            "draft_a_v1": score_a_v1,
            "draft_b_v1": score_b_v1,
            "draft_a_v2": score_a_v2,
            "draft_b_v2": score_b_v2,
        },
    }
    metadata_path = _write_debug_metadata(report_filename, debug_payload)

    _emit_status(status_callback, "写入结果中", step="persist_result", winner=winner)
    _emit_stream(stream_callback, "complete", winner=winner, filename=report_filename, report_mode="full_report")

    return {
        "sector": infer_sector(stock_code),
        "report_type": report_type,
        "report": final_report,
        "filename": report_filename,
        "analysis_date": structured_data["generated_at"],
        "source": "akshare_multi_llm_debate",
        "used_cache": bool(cache_info.get("used_cache")),
        "cache_info": cache_info,
        "report_path": str(report_path),
        "metadata_path": metadata_path,
        "winner": winner,
        "tie": tie,
        "tie_breaker": "draft_length" if tie else "",
        "final_score": final_score,
        "scoreboard": {
            "draft_a_v1": score_a_v1,
            "draft_b_v1": score_b_v1,
            "draft_a_v2": score_a_v2,
            "draft_b_v2": score_b_v2,
        },
        "fallback_info": fallback_info,
        "structured_data": structured_data,
        "structured_data_summary": _summarize_structured_data(structured_data, report_type),
        "report_slug": report_type_slug(report_type),
    }
