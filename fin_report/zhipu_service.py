import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib import error, parse, request

from fin_report.llm_clients import get_llm_config


from fin_report.llm_clients import get_llm_config


BASE_DIR = Path(__file__).resolve().parent.parent
RESULT_DIR = Path(os.getenv("FIN_REPORT_HOME", str(BASE_DIR)))
if not RESULT_DIR.is_absolute():
    RESULT_DIR = BASE_DIR / RESULT_DIR
RESULT_DIR = RESULT_DIR.resolve() / "result"
RESULT_DIR.mkdir(parents=True, exist_ok=True)

_LLM_CONFIG = get_llm_config()
API_URL = _LLM_CONFIG["api_url"]
API_KEY = _LLM_CONFIG["api_key"]
API_MODEL = _LLM_CONFIG["default_model"]

REPORT_TYPE_CONFIG = {
    "股票分析报告": {
        "slug": "stock_analysis",
        "title": "股票分析报告",
        "summary": "请输出完整股票研究报告，突出评级、目标价、投资逻辑、财务分析、估值分析和投资建议。",
        "outline": """
## 1. 报告摘要
- 公司名称、股票代码、所属行业
- 当前评级：买入 / 增持 / 中性 / 减持 / 卖出
- 目标价 / 估值区间
- 核心观点摘要（3条以内）
- 主要风险提示
## 2. 公司概况
- 公司主营业务
- 收入结构与利润结构
- 核心产品 / 服务
- 市场地位与竞争优势
- 股权结构、管理层情况
## 3. 行业分析
- 行业发展阶段与市场空间
- 政策环境与监管因素
- 产业链位置
- 行业竞争格局
- 行业驱动因素与未来趋势
## 4. 投资逻辑
- 公司为什么值得关注
- 业绩增长的核心驱动因素
- 护城河在哪里
- 与同行相比的优势
- 当前市场是否低估 / 高估了某些因素
## 5. 财务分析
### 5.1 收入分析
- 营收规模与增速
- 分业务 / 分地区收入变化
- 收入增长原因
### 5.2 盈利能力分析
- 毛利率、净利率、ROE、ROA
- 期间费用率变化
- 盈利改善或承压原因
### 5.3 现金流与资产质量
- 经营性现金流
- 应收账款、存货、资本开支
- 负债结构、偿债能力
### 5.4 财务指标总结
- 近3–5年主要财务指标对比
- 与同行业可比公司横向对比
## 6. 竞争格局与可比公司分析
- 主要竞争对手是谁
- 公司与可比公司的差异
- 市占率、盈利能力、估值对比
- 公司在行业中的相对位置
## 7. 催化因素
- 新产品发布
- 政策利好
- 行业景气回升
- 订单增长 / 业绩超预期
- 并购重组 / 国际化进展
## 8. 风险因素
- 行业需求不及预期
- 原材料价格波动
- 市场竞争加剧
- 政策变化风险
- 新业务推进不及预期
- 海外市场、汇率、地缘风险
## 9. 盈利预测
- 未来2–3年营收预测
- 未来2–3年净利润预测
- EPS预测
- 关键假设说明
## 10. 估值分析
- PE估值
- PB估值
- EV/EBITDA
- DCF估值
- 目标价测算逻辑
## 11. 结论与投资建议
- 重申核心逻辑
- 明确评级
- 明确目标价
- 给出对应时间维度（如6个月/12个月）
- 简洁总结为什么现在值得买/不值得买
""".strip(),
    },
    "前景分析": {
        "slug": "prospect_analysis",
        "title": "股票前景分析报告",
        "summary": "请输出完整前景分析报告，突出未来成长空间、情景分析、股价驱动因素与投资期限建议。",
        "outline": """
## 1. 报告摘要
- 投资结论：看多 / 中性 / 谨慎
- 评级建议：买入 / 增持 / 持有 / 减持
- 目标价区间：结合 6-12 个月周期
- 核心观点：用 3 条概括最重要的逻辑
- 主要风险：一句话点明最大不确定性
## 2. 公司概况
- 公司简介与发展历程
- 主营业务与收入结构
- 区域布局与客户结构
- 行业地位与市场份额
- 管理层与股权结构
## 3. 行业与宏观环境分析
- 行业所处阶段：成长 / 成熟 / 周期 / 下行
- 行业规模、增速、竞争格局
- 政策环境与监管影响
- 宏观因素：利率、汇率、消费、资本开支等
- 行业关键跟踪指标
## 4. 公司基本面分析
### 4.1 成长性
- 营收增长趋势
- 业务分部增长贡献
- 新产品、新市场、新客户带来的增量
### 4.2 盈利能力
- 毛利率、净利率、ROE、ROIC
- 成本控制能力
- 费用率变化
### 4.3 财务质量
- 经营现金流
- 资产负债结构
- 应收、存货、资本开支
- 财务稳健性与偿债能力
## 5. 核心竞争力分析
- 商业模式是否清晰
- 护城河来源：品牌、技术、渠道、成本、规模
- 与主要竞争对手对比
- 公司优势与短板
## 6. 股价驱动因素分析
- 业绩增长驱动
- 行业景气改善
- 产品涨价 / 降本增效
- 产能释放 / 海外扩张 / 并购整合
- 政策催化、事件催化、市场风格切换
## 7. 估值分析
- 估值方法选择：PE / PB / PS / EV/EBITDA / DCF / SOTP
- 历史估值区间对比
- 同行业可比公司估值对比
- 当前估值是否高估或低估
- 目标价测算逻辑
## 8. 情景分析
- 乐观情景：核心假设、业绩弹性、估值提升空间
- 基准情景：最可能出现的路径
- 悲观情景：下行风险与估值底部
- 各情景对应目标价和概率
## 9. 风险提示
- 行业需求不及预期
- 政策或监管变化
- 原材料价格波动
- 竞争加剧导致利润率下滑
- 海外市场、汇率、地缘政治风险
- 管理层执行风险
## 10. 最终结论
- 是否值得配置
- 投资期限建议：短期 / 中期 / 长期
- 适合的投资者类型
- 关键跟踪指标与后续观察点
""".strip(),
    },
    "风险预测": {
        "slug": "risk_forecast",
        "title": "股票风险预测报告",
        "summary": "请输出完整风险预测报告，突出风险识别框架、预测方法、情景压力测试、风险评分与应对建议。",
        "outline": """
## 1. 报告摘要
- 研究对象：公司名称 / 股票代码 / 所属行业
- 报告日期：YYYY-MM-DD
- 风险结论：低 / 中 / 高
- 未来观察周期：1个月 / 3个月 / 6个月 / 12个月
- 核心判断：一句话说明未来主要风险来源
- 重点预警：列出 3 个最需要关注的风险点
## 2. 研究范围与目标
- 报告目的
- 覆盖范围：基本面风险 / 行业风险 / 市场风险 / 政策风险 / 技术面风险 / 舆情与事件风险
- 预测周期与适用场景说明
## 3. 标的基本情况
- 公司简介
- 主营业务与收入结构
- 市值、估值水平、行业地位
- 历史股价表现
- 近期重大事项概览
## 4. 风险识别框架
### 4.1 基本面风险
### 4.2 行业与竞争风险
### 4.3 宏观与市场风险
### 4.4 政策与合规风险
### 4.5 交易与流动性风险
### 4.6 事件驱动风险
## 5. 风险预测方法
### 5.1 数据来源
### 5.2 预测维度
### 5.3 分析方法
## 6. 关键风险指标评估
- 股价波动率
- Beta
- 最大回撤
- 市盈率 / 市净率分位数
- 资产负债率
- 经营现金流 / 净利润匹配度
- 毛利率、净利率变化
- 应收账款周转率
- 存货周转率
- 大股东质押比例
- 解禁规模
- 舆情负面占比
- 请给出风险评分说明
## 7. 情景分析与压力测试
### 7.1 乐观情景
### 7.2 基准情景
### 7.3 悲观情景
## 8. 风险评分与结论
- 综合风险评分
- 当前总体风险等级
- 未来一段时间主要风险方向
- 最可能触发风险的关键变量
- 是否需要预警升级
## 9. 风险应对建议
### 9.1 对投资者
### 9.2 对研究/风控部门
## 10. 重点监测清单
- 下期财报发布时间
- 政策落地时间点
- 解禁日期
- 股东减持计划
- 行业景气指标
- 市场风格变化
- 舆情突发事件
## 11. 附录
- 数据口径说明
- 模型假设
- 指标定义
- 风险免责声明
""".strip(),
    },
    "行业市场分析": {
        "slug": "industry_market",
        "title": "股票行业市场分析报告",
        "summary": "请输出完整行业市场分析报告，突出宏观与政策、产业链、竞争格局、二级市场表现和行业投资建议。",
        "outline": """
## 1. 报告摘要
- 行业当前所处阶段：上行、调整、复苏、成熟
- 核心结论：看多 / 中性 / 谨慎
- 主要驱动因素：政策、需求、成本、技术、出口、资本开支等
- 关键风险提示
- 投资建议：关注板块、细分赛道、龙头公司
## 2. 行业定义与研究范围
- 行业概念界定
- 产业链结构：上游、中游、下游
- 细分赛道划分
- 报告覆盖范围与口径说明
- 对标指数 / 板块说明
## 3. 宏观与政策环境分析
- 宏观经济背景：GDP、利率、通胀、消费、投资、出口
- 产业政策与监管环境
- 财税、补贴、环保、准入、海外贸易政策影响
- 政策对行业景气度和估值的传导机制
## 4. 行业发展现状
- 行业市场规模与增速
- 近3到5年发展趋势
- 当前供需格局
- 行业所处生命周期
- 国内外市场对比
## 5. 行业驱动因素分析
- 需求端驱动
- 供给端驱动
- 成本端变化
- 技术与创新驱动
- 资本市场情绪和估值驱动
## 6. 行业竞争格局分析
- 市场集中度（CR3、CR5、CR10）
- 主要企业市场份额
- 龙头企业竞争优势
- 行业壁垒：技术、资金、渠道、品牌、资质
- 潜在进入者与替代品威胁
## 7. 产业链分析
- 上游：原材料 / 设备 / 资源端
- 中游：制造 / 加工 / 服务核心环节
- 下游：应用场景与客户结构
- 产业链利润分配
- 关键瓶颈与核心卡点
## 8. 财务与经营指标分析
- 行业整体营收增速
- 毛利率、净利率、ROE、ROIC
- 资产负债率、现金流、资本开支
- 库存、应收、周转效率
- 龙头公司与行业平均对比
## 9. 二级市场表现分析
- 行业指数走势
- 相对大盘 / 创业板 / 沪深300 的超额收益
- 估值水平：PE、PB、PS、EV/EBITDA
- 历史估值分位
- 资金面分析：北向资金、主力资金、机构持仓
## 10. 重点公司对比分析
- 龙头公司名单
- 商业模式对比
- 财务数据对比
- 估值对比
- 核心竞争力对比
- 未来成长性排序
## 11. 行业景气度与未来趋势判断
- 未来1到3年行业空间
- 景气拐点判断
- 关键变量预测：价格、销量、成本、利润
- 乐观 / 中性 / 悲观三种情景分析
## 12. 投资逻辑与建议
- 行业投资主线
- 推荐细分方向
- 重点关注公司类型：龙头、成长、困境反转、高分红
- 短期催化剂与中长期逻辑
- 配置建议
## 13. 风险提示
- 政策不及预期
- 需求下滑
- 原材料价格波动
- 行业竞争加剧
- 海外市场波动
- 技术替代风险
- 估值回调风险
## 14. 附录
- 数据来源
- 指标口径说明
- 图表清单
- 名词解释
""".strip(),
    },
}


def _post_chat(messages: List[Dict[str, str]], temperature: float = 0.4, max_tokens: int = 4096) -> str:
    payload = {
        "model": API_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    req = request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        opener = request.build_opener(request.ProxyHandler({}))
        with opener.open(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"API HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"API request failed: {exc}") from exc

    try:
        return data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        raise RuntimeError(f"API response format error: {data}") from exc


def _clean_markdown_output(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```markdown"):
        cleaned = cleaned[len("```markdown"):].strip()
    elif cleaned.startswith("```md"):
        cleaned = cleaned[len("```md"):].strip()
    elif cleaned.startswith("```"):
        cleaned = cleaned[len("```"):].strip()
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3].strip()
    # Strip LLM "thinking" preamble — keep only content from first "# " heading
    heading_idx = cleaned.find("\n# ")
    if heading_idx != -1 and not cleaned.startswith("#"):
        cleaned = cleaned[heading_idx + 1:]
    # Also handle case where report starts right after preamble without newline
    if not cleaned.startswith("#") and "# " in cleaned:
        idx = cleaned.find("# ")
        # Only cut if the "# " appears reasonably early (first 200 chars)
        if 0 < idx < 200:
            cleaned = cleaned[idx:]
    return cleaned


def infer_sector(stock_code: str) -> str:
    normalized = (stock_code or "").upper()
    if normalized.startswith(("600", "601", "603", "605")):
        return "主板"
    if normalized.startswith("688"):
        return "科创板"
    if normalized.startswith("300"):
        return "创业板"
    if normalized.startswith(("000", "001", "002", "003")):
        return "深市主板"
    try:
        from fin_report.akshare_service import normalize_stock_code
        if normalize_stock_code(stock_code).get("market") == "BJ":
            return "北交所"
    except Exception:
        pass
    return "未知板块"


def normalize_report_type(report_type: str) -> str:
    if report_type in REPORT_TYPE_CONFIG:
        return report_type
    return "股票分析报告"


def report_type_slug(report_type: str) -> str:
    return REPORT_TYPE_CONFIG[normalize_report_type(report_type)]["slug"]


def get_report_filename(stock_code: str, stock_name: str, report_type: str) -> str:
    import re
    if not re.fullmatch(r"\d{6}(?:\.(?:SH|SS|SZ|BJ))?", stock_code.upper()):
        raise ValueError("无效的股票代码")
    if not stock_name or any(ch in stock_name for ch in '/\\<>:"|?*\x00'):
        raise ValueError("无效的股票名称")
    slug = report_type_slug(report_type)
    return f"{stock_code}_{stock_name}_{slug}.md"


def get_report_path(stock_code: str, stock_name: str, report_type: str) -> Path:
    return RESULT_DIR / get_report_filename(stock_code, stock_name, report_type)


def find_report_path(filename: str) -> Path:
    """兼容纯代码、交易所后缀及旧股票分析报告文件名。"""
    import re
    if Path(filename).name != filename or any(ch in filename for ch in '/\\:\x00'):
        raise ValueError("无效的文件名")
    match = re.fullmatch(r"(\d{6})(?:\.(SH|SS|SZ|BJ))?_(.+)_(stock_analysis|analysis_report|股票分析报告|prospect_analysis|risk_forecast|industry_market)\.md", filename, re.I)
    if not match:
        raise ValueError("无效的报告文件名")
    pure, market, name, slug = match.groups()
    get_report_filename(pure, name, "股票分析报告")
    codes = [pure]
    if market:
        codes.insert(0, f"{pure}.{market.upper()}")
    if pure.startswith(("6", "9")):
        codes.extend([f"{pure}.SH", f"{pure}.SS"])
    elif pure.startswith(("0", "3")):
        codes.append(f"{pure}.SZ")
    else:
        codes.append(f"{pure}.BJ")
    slugs = [slug]
    if slug in ("stock_analysis", "analysis_report", "股票分析报告"):
        slugs.extend(["stock_analysis", "analysis_report", "股票分析报告"])
    matches = []
    for code in dict.fromkeys(codes):
        for candidate_slug in dict.fromkeys(slugs):
            path = RESULT_DIR / f"{code}_{name}_{candidate_slug}.md"
            if path.is_file() and path.resolve().parent == RESULT_DIR:
                matches.append(path)
    if matches:
        return max(matches, key=lambda path: path.stat().st_mtime)
    path = RESULT_DIR / filename
    if path.resolve().parent != RESULT_DIR:
        raise ValueError("无效的报告路径")
    return path


def load_cached_report_text(stock_code: str, stock_name: str, report_type: str) -> Optional[str]:
    report_path = get_report_path(stock_code, stock_name, report_type)
    if report_path.exists():
        return report_path.read_text(encoding="utf-8")
    return None


def _report_prompt(stock_code: str, stock_name: str, sector: str, report_type: str) -> str:
    report_type = normalize_report_type(report_type)
    config = REPORT_TYPE_CONFIG[report_type]
    today = datetime.now().strftime("%Y-%m-%d")
    return f"""
你是一名资深中文金融分析师。请为以下 A 股标的撰写一份高质量、结构完整、可直接展示给用户的 Markdown 报告。

【标的信息】
- 公司名称：{stock_name}
- 股票代码：{stock_code}
- 所属板块：{sector}
- 报告类型：{report_type}
- 报告日期：{today}

【写作目标】
{config["summary"]}

【硬性要求】
1. 必须严格按照下列标题结构输出，不得擅自删减大标题。
2. 除非你能确认真实可靠的数据，否则不要编造精确数值。遇到缺少实时财务、估值、行业数据时，请明确写出“当前缺少可验证的最新数据/公告，本节基于历史表现与通用研究框架进行审慎分析”。
3. 投资建议、评级、目标价、估值结论都必须使用审慎、合规、非承诺性表述。
4. 风险提示必须具体，不能只写空泛套话。
5. 全文必须是中文 Markdown，不要输出 JSON，不要输出代码块，不要输出思维链。
6. 必须有结论，但不能出现“稳赚”“确定上涨”“闭眼买”等违规表达。

【输出标题结构】
# {stock_name}（{stock_code}）{config["title"]}
{config["outline"]}

【补充风格要求】
1. 每个一级章节都要写出实质内容，不要只列标题。
2. 适合使用列表的地方可以使用项目符号，但不要把整篇报告写成空洞提纲。
3. 如果涉及评级、目标价、估值区间、盈利预测，请在信息不足时给出“区间式、条件式、假设式”表达，而不是伪造确定数字。
4. 结尾加入简短免责声明，说明仅供参考，不构成个性化投资建议。
""".strip()


def generate_stock_report(stock_code: str, stock_name: str, report_type: str) -> Dict[str, Any]:
    report_type = normalize_report_type(report_type)
    sector = infer_sector(stock_code)
    report_path = get_report_path(stock_code, stock_name, report_type)
    cached_report = load_cached_report_text(stock_code, stock_name, report_type)

    try:
        report_text = _post_chat(
            [
                {
                    "role": "system",
                    "content": "你是严谨、专业、注重合规表达的中文证券研究助手。",
                },
                {
                    "role": "user",
                    "content": _report_prompt(stock_code, stock_name, sector, report_type),
                },
            ],
            temperature=0.45,
            max_tokens=7000,
        )
        report_text = _clean_markdown_output(report_text)
        if not report_text.strip():
            raise RuntimeError("模型返回空报告")

        report_path.write_text(report_text, encoding="utf-8")
        return {
            "sector": sector,
            "report_type": report_type,
            "report": report_text,
            "filename": report_path.name,
            "analysis_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": "zhipu_api",
            "used_cache": False,
        }
    except Exception as exc:
        if cached_report:
            return {
                "sector": sector,
                "report_type": report_type,
                "report": cached_report,
                "filename": report_path.name,
                "analysis_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "source": "local_cache",
                "used_cache": True,
                "fallback_reason": str(exc),
            }
        raise


def _build_chat_messages(
    question: str,
    stock_code: str = "",
    stock_name: str = "",
    report_type: str = "",
    report_content: str = "",
    conversation_history: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    conversation_history = conversation_history or []
    report_type = normalize_report_type(report_type) if report_type else ""

    stock_context = ""
    if stock_code or stock_name:
        stock_context = f"当前关注标的：{stock_name or '未指定'}（{stock_code or '未指定'}）。"
    if report_type:
        stock_context = f"{stock_context}\n当前关联报告类型：{report_type}。".strip()

    report_context = "当前没有可用报告，请按通用知识直接作答。"
    if report_content:
        report_context = (
            "以下是可参考的报告内容。若用户问题与报告相关，请优先参考报告；若超出报告范围，仍然正常作答：\n\n"
            f"{report_content[:15000]}"
        )

    messages: List[Dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "你是中文智能助手，既能回答股票报告相关问题，也能回答一般性知识问题。"
                "如涉及投资，请保持审慎、合规、直接，不要输出思维链。"
            ),
        },
        {
            "role": "system",
            "content": f"{stock_context}\n\n{report_context}".strip(),
        },
    ]

    for item in conversation_history[-10:]:
        role = item.get("role", "")
        content = item.get("content", "").strip()
        if not content:
            continue
        if role == "assistant":
            messages.append({"role": "assistant", "content": content})
        elif role == "system":
            continue
        else:
            messages.append({"role": "user", "content": content})

    messages.append({"role": "user", "content": question})
    return messages


def answer_user_question(
    question: str,
    stock_code: str = "",
    stock_name: str = "",
    report_type: str = "",
    conversation_history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    report_content = ""
    if stock_code and stock_name and report_type:
        report_content = load_cached_report_text(stock_code, stock_name, report_type) or ""

    answer = _clean_markdown_output(_post_chat(
        _build_chat_messages(
            question=question,
            stock_code=stock_code,
            stock_name=stock_name,
            report_type=report_type,
            report_content=report_content,
            conversation_history=conversation_history,
        ),
        temperature=0.7,
        max_tokens=2500,
    ))
    return {
        "answer": answer,
        "used_report": bool(report_content),
        "source": "zhipu_api",
    }


def build_read_report_url(filename: str) -> str:
    return "/read_report/" + parse.quote(filename)
