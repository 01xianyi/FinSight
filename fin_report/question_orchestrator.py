import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fin_report.akshare_service import fetch_financial_summary, fetch_stock_spot, normalize_stock_code
from fin_report.llm_clients import get_generator_a_client
from fin_report.zhipu_service import _clean_markdown_output

logger = logging.getLogger(__name__)
StreamCallback = Optional[Callable[[str, Dict[str, Any]], None]]


def parse_report_filename(report_filename: str) -> Dict[str, str]:
    stem = Path(report_filename).stem
    parts = stem.split("_")
    if len(parts) < 3:
        return {"stock_code": "", "stock_name": "", "report_type_slug": ""}
    return {
        "stock_code": parts[0],
        "stock_name": parts[1],
        "report_type_slug": "_".join(parts[2:]),
    }


def _emit_stream(callback: StreamCallback, event: str, **details: Any) -> None:
    if callback:
        callback(event, details)


def _build_question_messages(
    question: str,
    stock_code: str,
    stock_name: str,
    report_content: str,
    conversation_history: List[Dict[str, str]] | None = None,
    financial_context: str = "",
) -> List[Dict[str, str]]:
    conversation_history = conversation_history or []
    return [
        {
            "role": "system",
            "content": (
                "你是中文金融问答助手。"
                "回答时整合以下信息源：1) 已生成的分析报告 2) 实时财务数据。"
                "必须优先给出清晰结论，并显式区分'报告已有分析'与'实时数据补充'。"
                "若数据不足以回答，请明确说明，但表达要自然、专业。"
                "不要编造数据，不要使用'注：因数据接口限制'等突兀字眼。"
            ),
        },
        {
            "role": "system",
            "content": (
                f"当前股票：{stock_name}（{stock_code}）。\n\n"
                f"## 已生成分析报告\n{report_content[:8000]}\n\n"
                f"{financial_context}"
                "请结合以上信息回答用户问题，优先使用报告中的分析框架，"
                "并用实时财务数据补充或验证报告结论。"
            ),
        },
        *[
            {"role": item.get("role", "user"), "content": item.get("content", "").strip()}
            for item in conversation_history[-10:]
            if item.get("content", "").strip()
        ],
        {"role": "user", "content": question},
    ]


def _safe_generate_answer(
    client: Any,
    messages: List[Dict[str, str]],
    fallback: str = "",
    stream_callback: StreamCallback = None,
) -> Dict[str, Any]:
    try:
        content = _clean_markdown_output(
            client.generate(
                messages,
                temperature=0.3,
                max_tokens=1800,
                stream_callback=(lambda chunk: _emit_stream(stream_callback, "answer_chunk", chunk=chunk)) if stream_callback else None,
            )
        )
        return {"ok": bool(content.strip()), "content": content, "error": "" if content.strip() else "模型返回空内容"}
    except Exception as exc:
        return {"ok": False, "content": fallback, "error": str(exc)}


def _report_only_answer(question: str, report_content: str) -> str:
    excerpt = report_content[:4000] if report_content else "当前无可用报告内容。"
    return (
        "当前无法完成联网增强问答，以下为基于现有报告内容的回退回答。\n\n"
        f"你的问题：{question}\n\n"
        f"可参考报告摘要/片段：\n{excerpt}\n\n"
        "建议：如需更准确回答，请稍后重试，或基于报告中的具体章节继续提问。"
    )


def answer_user_question(
    question: str,
    report_filename: str,
    report_content: str,
    conversation_history: List[Dict[str, str]] | None = None,
    stream_callback: StreamCallback = None,
) -> Dict[str, Any]:
    meta = parse_report_filename(report_filename)
    stock_code = meta["stock_code"]
    stock_name = meta["stock_name"]
    if not stock_code:
        raise ValueError("无法从报告文件名解析股票代码")

    # 拉取实时财务数据注入上下文
    financial_context = ""
    try:
        fin_summary = fetch_financial_summary(stock_code)
        latest = fin_summary.get("latest", {})
        spot_data = {}
        try:
            spot_data = fetch_stock_spot(stock_code)
        except Exception:
            pass

        key_metrics = {
            "最新价": spot_data.get("最新价"),
            "涨跌幅": spot_data.get("涨跌幅"),
            "营业总收入": latest.get("营业总收入"),
            "净利润": latest.get("净利润"),
            "毛利率": latest.get("毛利率"),
            "净利率": latest.get("销售净利率"),
            "ROE": latest.get("净资产收益率(ROE)"),
            "资产负债率": latest.get("资产负债率"),
            "经营现金流": latest.get("经营现金流量净额"),
            "每股收益": latest.get("基本每股收益"),
        }
        # 格式化数字
        def _fmt(v):
            if v is None:
                return "N/A"
            if isinstance(v, float) and abs(v) > 1e8:
                return f"{v/1e8:.2f}亿"
            if isinstance(v, float) and abs(v) > 1e4:
                return f"{v/1e4:.2f}万"
            if isinstance(v, float):
                return f"{v:.2f}"
            return str(v)

        metrics_lines = [f"- {k}: {_fmt(v)}" for k, v in key_metrics.items()]
        financial_context = (
            "## 实时财务数据（Sina 源）\n"
            + "\n".join(metrics_lines)
            + "\n\n"
        )
        logger.info("[QA] 注入财务数据 stock=%s metrics=%d", stock_code, len(key_metrics))
    except Exception as exc:
        logger.warning("[QA] 获取财务数据失败: %s", exc)

    _emit_stream(stream_callback, "status", message="正在整合数据并生成回答")
    client = get_generator_a_client()
    primary = _safe_generate_answer(
        client,
        _build_question_messages(
            question=question,
            stock_code=stock_code,
            stock_name=stock_name,
            report_content=report_content,
            conversation_history=conversation_history,
            financial_context=financial_context,
        ),
        stream_callback=stream_callback,
    )

    fallback_mode = "none"
    answer = primary["content"]
    if not primary["ok"]:
        answer = _report_only_answer(question, report_content)
        fallback_mode = "report_only"
        _emit_stream(stream_callback, "answer_chunk", chunk=answer)

    _emit_stream(stream_callback, "complete", fallback_mode=fallback_mode)
    return {
        "answer": answer,
        "used_report": bool(report_content),
        "used_structured_data": bool(financial_context),
        "source": "llm_with_live_financial_data",
        "stock_code": stock_code,
        "stock_name": stock_name,
        "fallback_mode": fallback_mode,
        "fallback_reason": primary["error"],
    }
