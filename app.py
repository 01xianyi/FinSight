from flask import Flask, render_template, request, redirect, url_for, session, jsonify, Response, stream_with_context
from flask.json.provider import DefaultJSONProvider
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from werkzeug.security import generate_password_hash, check_password_hash
import uuid
import json
import time
import datetime
import threading
import logging
import traceback
import random
import os
import sys
import secrets
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

sys.path.append(str(Path(__file__).parent / "fin_report"))

from fin_report.report_orchestrator import generate_debated_report
from fin_report.zhipu_service import report_type_slug, get_report_filename, find_report_path, RESULT_DIR, REPORT_TYPE_CONFIG
from fin_report.llm_clients import get_llm_config
from fin_report.akshare_service import CACHE_DIR, normalize_stock_code, fetch_stock_history, fetch_stock_notices, fetch_stock_research_reports, fetch_stock_news, fetch_financial_timeline, fetch_macro_snapshot, fetch_industry_board_snapshot
from fin_report.question_orchestrator import answer_user_question
from fin_report.stock_search import search_stocks
# 修改日志配置部分
logging.basicConfig(
    level=logging.INFO,  # 将日志级别从DEBUG提升到INFO
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler("app.log"),  # 添加文件日志处理器
        logging.StreamHandler(),
    ],
)

# 添加第三方库的日志级别控制
logging.getLogger("watchdog").setLevel(logging.WARNING)
logging.getLogger("transformers").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

app = Flask(__name__)


class SafeJSONProvider(DefaultJSONProvider):
    """把 NaN / Infinity 清洗成 null，保证响应始终是合法 JSON。"""

    @staticmethod
    def _clean(value):
        if isinstance(value, float):
            if value != value or value in (float('inf'), float('-inf')):
                return None
            return value
        if isinstance(value, dict):
            return {key: SafeJSONProvider._clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [SafeJSONProvider._clean(item) for item in value]
        return value

    def dumps(self, obj, **kwargs):
        return super().dumps(self._clean(obj), **kwargs)


app.json = SafeJSONProvider(app)

secret_path = Path(app.instance_path) / "session_secret"
secret_path.parent.mkdir(parents=True, exist_ok=True)
if os.getenv("FLASK_SECRET_KEY"):
    app.secret_key = os.environ["FLASK_SECRET_KEY"]
else:
    try:
        with secret_path.open("x", encoding="utf-8") as secret_file:
            secret_file.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    app.secret_key = secret_path.read_text(encoding="utf-8").strip()
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///database.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db = SQLAlchemy(app)

# 生成中的正文片段（task_id -> {a, b, stage}），仅进程内使用，供轮询时展示
GENERATION_STREAMS = {}


def asset_version(filename: str) -> str:
    """静态资源指纹：文件修改时间，用于 URL 上的 ?v= 参数，避免缓存旧样式。"""
    try:
        path = os.path.join(app.static_folder or 'static', filename)
        return str(int(os.path.getmtime(path)))
    except OSError:
        return '1'


app.jinja_env.globals['asset_version'] = asset_version




# 用户模型
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(120), nullable=False)


# 公司模型
class Company(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    data = db.relationship("CompanyData", backref="company", lazy=True)


# 公司数据模型
class CompanyData(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey("company.id"), nullable=False)
    data_type = db.Column(db.String(50), nullable=False)
    data_content = db.Column(db.Text, nullable=False)


# 任务状态模型
class Task(db.Model):
    id = db.Column(db.String(36), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="处理中")
    result = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)


# 创建数据库表并初始化数据
def initialize_database():
    with app.app_context():
        db.create_all()
        # 兼容部署目录中已有的 SQLite 数据库，保留历史账号与任务。
        if "user_id" not in {column["name"] for column in inspect(db.engine).get_columns("task")}:
            db.session.execute(text("ALTER TABLE task ADD COLUMN user_id INTEGER REFERENCES user(id)"))
            db.session.commit()
        interrupted = Task.query.filter(Task.status.notin_(["完成", "失败"])).all()
        for task in interrupted:
            task.status = "失败"
            task.result = json.dumps({"error": "服务重启中断了报告生成，请重新生成"}, ensure_ascii=False)
        db.session.commit()

        # 添加示例公司数据
        if not Company.query.first():
            company1 = Company(name="公司A")
            company2 = Company(name="公司B")
            company3 = Company(name="公司C")
            db.session.add_all([company1, company2, company3])
            db.session.commit()

            data1 = CompanyData(
                company_id=company1.id,
                data_type="前景分析",
                data_content='{"analysis": "公司A的前景分析数据"}',
            )
            data2 = CompanyData(
                company_id=company1.id,
                data_type="风险预测",
                data_content='{"analysis": "公司A的风险预测数据"}',
            )
            data3 = CompanyData(
                company_id=company2.id,
                data_type="前景分析",
                data_content='{"analysis": "公司B的前景分析数据"}',
            )
            db.session.add_all([data1, data2, data3])
            db.session.commit()
            logger.info("创建了示例公司: [公司A, 公司B, 公司C]")


# 初始化数据库
initialize_database()


@app.before_request
def require_login():
    protected = {"chat", "read_report", "generate_report", "report_status", "task_status",
                 "ask_question", "generate_report_stream", "ask_question_stream", "api_search_stocks",
                 "api_reports", "api_stock_snapshot", "logout"}
    if request.endpoint in protected:
        if not session.get("user_id") or db.session.get(User, session["user_id"]) is None:
            session.clear()
            if request.endpoint == "chat":
                return redirect(url_for("login"))
            return jsonify({"error": "未登录"}), 401


def validate_stock_request():
    if request.endpoint in {"generate_report", "generate_report_stream", "ask_question", "ask_question_stream"}:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "无效的请求参数"}), 400
        code = data.get("stock_code", "")
        name = data.get("stock_name", "") or data.get("company_name", "")
        if not isinstance(code, str) or not isinstance(name, str):
            return jsonify({"error": "无效的股票参数"}), 400
        if not isinstance(data.get("report_type", ""), str) or not isinstance(data.get("question", ""), str):
            return jsonify({"error": "无效的请求参数"}), 400
        history = data.get("conversation_history", [])
        if not isinstance(history, list) or any(
            not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}
            or not isinstance(item.get("content"), str) for item in history
        ):
            return jsonify({"error": "无效的对话记录"}), 400
        try:
            get_report_filename(code.strip(), name.strip(), "股票分析报告")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400


app.before_request(validate_stock_request)


# 登录页面
@app.route("/")
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")

        with app.app_context():
            user = User.query.filter_by(username=username).first()
            logger.debug(f"登录尝试: {username}")
            if user and check_password_hash(user.password, password):
                session["user_id"] = user.id
                logger.info(f"用户 {username} 登录成功")
                return redirect(url_for("chat"))

        return render_template("login.html", error="账号或密码错误，请重新输入。", username=username), 400
    return render_template("login.html")


# 注册页面
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        confirm_password = request.form.get("confirmPassword")
        if not username or not password or not confirm_password:
            return render_template("register.html", error="请填写完整信息。", username=username), 400
        if password != confirm_password:
            return render_template("register.html", error="两次输入的密码不一致。", username=username), 400

        with app.app_context():
            existing_user = User.query.filter_by(username=username).first()
            if existing_user:
                return render_template("register.html", error="用户名已被使用，请换一个试试。", username=username), 400

            hashed_password = generate_password_hash(password)
            new_user = User(username=username, password=hashed_password)
            db.session.add(new_user)
            db.session.commit()
            logger.info(f"新用户注册: {username}")

        return redirect(
            url_for("register_success", username=username, password="******")
        )
    return render_template("register.html")


# 注册成功页面
@app.route("/register-success")
def register_success():
    username = request.args.get("username")
    password = request.args.get("password", "******")  # 安全起见，不传递实际密码
    return render_template(
        "register-success.html", username=username, password=password
    )


# 聊天界面
@app.route("/chat")
def chat():
    if "user_id" not in session:
        return redirect(url_for("login"))

    user = db.session.get(User, session['user_id'])
    return render_template("chat.html", user=user, model=get_llm_config()['default_model'])


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def report_summary(path):
    stem = path.stem
    report_type = "股票分析报告"
    for label, config in REPORT_TYPE_CONFIG.items():
        suffixes = [config['slug']]
        if label == "股票分析报告":
            suffixes += ['analysis_report', '股票分析报告']
        suffix = next((suffix for suffix in suffixes if stem.endswith('_' + suffix)), None)
        if suffix:
            stock_code, stock_name = stem[:-(len(suffix) + 1)].split('_', 1)
            report_type = label
            break
    else:
        raise ValueError("无效的报告文件名")
    text_content = path.read_text(encoding='utf-8')
    metadata = {}
    meta_path = RESULT_DIR / 'metadata' / (path.stem + '.json')
    if meta_path.is_file():
        try:
            metadata = json.loads(meta_path.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            pass
    fallback = metadata.get('winner') == 'structured_fallback' or '回退报告' in text_content[:500]
    score_key = 'draft_b_v2' if metadata.get('winner') == 'generator_b' else 'draft_a_v2'
    score = metadata.get('scores', {}).get(score_key, {}).get('total_score')
    return {
        'filename': path.name, 'stock_code': stock_code, 'stock_name': stock_name,
        'report_type': report_type, 'report_slug': report_type_slug(report_type),
        'created_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(path.stat().st_mtime)),
        'timestamp': path.stat().st_mtime, 'characters': len(text_content),
        'report_mode': 'structured_fallback' if fallback else 'full_report',
        'score': score, 'winner': metadata.get('winner'),
        # 平局时两个修订稿同分，胜出方按篇幅判定；界面不应表述为"A 胜出"
        'tie': bool(metadata.get('tie')),
        'tie_breaker': metadata.get('tie_breaker', ''),
    }


@app.route("/api/reports")
def api_reports():
    reports = {}
    for path in RESULT_DIR.glob('*.md'):
        try:
            find_report_path(path.name)
            item = report_summary(path)
            key = (normalize_stock_code(item['stock_code'])['pure'], item['stock_name'], item['report_slug'])
            if key not in reports or reports[key]['timestamp'] < item['timestamp']:
                reports[key] = item
        except (ValueError, OSError):
            continue
    return jsonify({'reports': sorted(reports.values(), key=lambda item: item['timestamp'], reverse=True)})


@app.route("/api/reports/<path:filename>", methods=["DELETE"])
def delete_report(filename):
    """删除报告库中的一份报告及其生成元数据。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401

    try:
        report_path = find_report_path(filename)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    if not report_path.is_file():
        return jsonify({'error': '报告不存在'}), 404

    # 报告库会把同一标的、同一类型的历史命名别名合并成一条记录。
    # 删除时一并清理这些别名，避免旧文件在刷新后重新出现。
    try:
        target = report_summary(report_path)
    except (OSError, ValueError):
        return jsonify({'error': '报告信息无法读取'}), 400

    targets = []
    for candidate in RESULT_DIR.glob('*.md'):
        try:
            item = report_summary(candidate)
        except (OSError, ValueError):
            continue
        if (
            normalize_stock_code(item['stock_code'])['pure'] == normalize_stock_code(target['stock_code'])['pure']
            and item['stock_name'] == target['stock_name']
            and item['report_slug'] == target['report_slug']
        ):
            targets.append(candidate)

    metadata_dir = RESULT_DIR / 'metadata'
    deleted = []
    for path in targets or [report_path]:
        try:
            path.unlink()
            deleted.append(path.name)
        except FileNotFoundError:
            continue
        meta_path = metadata_dir / f'{path.stem}.json'
        try:
            meta_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning('删除报告元数据失败: %s', meta_path)

    if not deleted:
        return jsonify({'error': '报告不存在'}), 404
    return jsonify({'deleted': deleted})


@app.route("/api/stock_snapshot")
def api_stock_snapshot():
    code = request.args.get('code', '').strip()
    try:
        get_report_filename(code, 'snapshot', '股票分析报告')
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    pure = normalize_stock_code(code)['pure']
    bundle = {}
    cache_path = CACHE_DIR / (pure + '.json')
    if cache_path.is_file():
        try:
            bundle = json.loads(cache_path.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            pass
    history = bundle.get('history', {})
    if not history.get('records') or request.args.get('refresh') == '1':
        try:
            history = fetch_stock_history(code)
        except Exception:
            logger.warning('价格走势暂不可用: %s', code)
    snapshot = {
        'spot': bundle.get('spot', {}), 'financial': bundle.get('financial', {}).get('latest', {}),
        'history': history, 'generated_at': bundle.get('generated_at'),
        'price_date': history.get('summary', {}).get('end_date'),
    }
    # 数据源的 NaN/Infinity 缺失值需要转为 null，浏览器才可解析 JSON。
    snapshot = json.loads(json.dumps(snapshot), parse_constant=lambda value: None)
    return jsonify(snapshot)


# 提交问题并生成报告 - 修改为异步处理
# 新增路由: 读取报告文件
@app.route("/read_report/<filename>")
def read_report(filename):
    """读取指定的报告文件并返回内容"""
    try:
        report_path = find_report_path(filename)

        # 检查文件是否存在
        if not report_path.exists():
            return jsonify({"error": "报告不存在"}), 404

        # 读取Markdown文件内容
        with open(report_path, "r", encoding="utf-8") as f:
            markdown_content = f.read()

        # 提取创建时间（使用time库而非datetime）
        try:
            file_mtime = report_path.stat().st_mtime
            creation_time = time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(file_mtime)
            )
        except:
            creation_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

        # 提取标题（假设第一行是标题）
        title = (
            markdown_content.split("\n")[0].replace("#", "").strip()
            if markdown_content
            else "股票分析报告"
        )

        # 返回JSON格式的报告数据
        return jsonify(
            {
                "title": title,
                "full_content": markdown_content,
                "creation_time": creation_time,
                "filename": report_path.name,
                "is_stale": time.time() - report_path.stat().st_mtime >= 86400,
                "report_info": report_summary(report_path),
            }
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        # 记录错误
        logger.error(f"读取报告出错: {str(e)}")
        # 返回500错误
        return jsonify({"error": f"处理请求时出错: {str(e)}"}), 500


# 新增路由: 生成报告
@app.route("/generate_report", methods=["POST"])
def generate_report():
    """生成新的分析报告 - 使用多智能体辩论系统"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401

    try:
        data = request.get_json(silent=True) or {}
        stock_code = data.get('stock_code', '').strip()
        stock_name = data.get('stock_name', '').strip() or data.get('company_name', '').strip()
        report_type = data.get('report_type', '股票分析报告').strip()
        force_regenerate = data.get('force_regenerate', False)

        if not stock_code or not stock_name:
            return jsonify({'error': '缺少必要参数'}), 400

        # 创建任务记录
        task_id = str(uuid.uuid4())
        with app.app_context():
            new_task = Task(id=task_id, user_id=session['user_id'], status='处理中')
            db.session.add(new_task)
            db.session.commit()
        
        logger.info(f"开始生成报告: {stock_code}_{stock_name}, task_id={task_id}")
        GENERATION_STREAMS[task_id] = {'a': '', 'b': '', 'stage': ''}

        def worker():
            # 采集阶段的逐项进度：服务端累积，前端每次轮询拿到完整快照
            collect_state: dict = {}

            def update_task_status(status: str, details: dict = None):
                with app.app_context():
                    task = db.session.get(Task, task_id)
                    if task:
                        task.status = status
                        if details:
                            payload = dict(details)
                            event = payload.pop('collect', None)
                            if event:
                                key = event.get('component', '')
                                if key:
                                    merged = dict(collect_state.get(key) or {})
                                    merged.update(event)
                                    collect_state[key] = merged
                            if collect_state:
                                payload['collect'] = collect_state
                            task.result = json.dumps({'progress': payload}, ensure_ascii=False)
                        db.session.commit()

            def stream_handler(event: str, details: dict = None):
                """把生成中的正文片段暂存起来，供前端轮询时实时展示。"""
                if event not in ('draft_chunk', 'report_chunk'):
                    return
                details = details or {}
                source = str(details.get('source', ''))
                chunk = details.get('chunk', '')
                if not chunk:
                    return
                if 'b' in source:
                    bucket = 'b'
                elif 'a' in source:
                    bucket = 'a'
                else:
                    # 回退摘要没有 a/b 之分，放进 a 槽位，前端按 stage 显示为结构化摘要
                    bucket = 'a'
                slot = GENERATION_STREAMS.setdefault(task_id, {'a': '', 'b': '', 'stage': '', 'slots': {}})
                slots = slot.setdefault('slots', {})
                # 每个写作阶段独立累计，避免初稿和修订稿的片段串在一起
                if event == 'report_chunk':
                    slots[source] = chunk[-6000:]
                else:
                    slots[source] = (slots.get(source, '') + chunk)[-6000:]
                slot[bucket] = slots[source]
                slot['stage'] = source

            try:
                # 调用学弟的多智能体辩论系统
                generation_result = generate_debated_report(
                    stock_code=stock_code,
                    stock_name=stock_name,
                    report_type=report_type,
                    status_callback=update_task_status,
                    stream_callback=stream_handler,
                    force_refresh=force_regenerate
                )
                
                logger.info(f"报告生成成功: {generation_result['filename']}, winner={generation_result.get('winner')}")
                
                # 更新任务状态为完成
                with app.app_context():
                    task = db.session.get(Task, task_id)
                    if task:
                        task.status = "完成"
                        task.result = json.dumps({
                            'filename': generation_result['filename'],
                            'report_path': generation_result['report_path'],
                            'winner': generation_result.get('winner'),
                            'final_score': generation_result.get('final_score', {}),
                            'sector': generation_result.get('sector', ''),
                            'analysis_date': generation_result.get('analysis_date', ''),
                            'report_slug': report_type_slug(report_type),
                            'report_mode': generation_result.get('fallback_info', {}).get('report_mode', 'full_report')
                        }, ensure_ascii=False)
                        db.session.commit()
                
            except Exception as e:
                logger.exception(f"报告生成失败: {str(e)}")
                with app.app_context():
                    task = db.session.get(Task, task_id)
                    if task:
                        task.status = '失败'
                        task.result = json.dumps({'error': str(e)}, ensure_ascii=False)
                        db.session.commit()

        # 启动后台线程
        thread = threading.Thread(target=worker)
        thread.daemon = True
        thread.start()

        return jsonify({
            'task_id': task_id,
            'status': '处理中',
            'message': '报告生成任务已启动'
        })

    except Exception as e:
        logger.exception(f"生成报告失败: {str(e)}")
        return jsonify({'error': str(e)}), 500
@app.route("/report_status/<task_id>")
def report_status(task_id):
    """检查报告生成状态"""
    try:
        # 直接查询数据库任务状态
        with app.app_context():
            task = db.session.get(Task, task_id)
            if task and task.user_id != session['user_id']:
                return jsonify({"error": "任务不存在"}), 404
            if task:
                if task.status == '完成':
                    result_data = {}
                    if task.result:
                        try:
                            result_data = json.loads(task.result)
                        except Exception:
                            result_data = {}
                    return jsonify({
                        "status": "完成",
                        "message": "报告已完成",
                        "filename": result_data.get("filename", ""),
                        "report_mode": result_data.get("report_mode", "full_report")
                    })
                elif task.status == '失败':
                    error_msg = "报告生成失败"
                    if task.result:
                        try:
                            result_data = json.loads(task.result)
                            error_msg = result_data.get('error', error_msg)
                        except:
                            pass
                    return jsonify({"status": "失败", "error": error_msg})
                else:
                    # 进程重启会带走工作线程，DB 里会永远停在"处理中"；超过 45 分钟直接判失败
                    if task.created_at and (datetime.datetime.utcnow() - task.created_at).total_seconds() > 45 * 60:
                        task.status = '失败'
                        task.result = json.dumps({'error': '服务重启或任务中断，这次研究没有完成，请重新生成。'}, ensure_ascii=False)
                        db.session.commit()
                        GENERATION_STREAMS.pop(task_id, None)
                        return jsonify({"status": "失败", "error": "服务重启或任务中断，这次研究没有完成，请重新生成。"})
                    result_data = json.loads(task.result) if task.result else {}
                    stream = GENERATION_STREAMS.get(task_id) or {}
                    stage = stream.get("stage", "")
                    slots = stream.get("slots") or {}
                    return jsonify({"status": "处理中", "stage": task.status,
                                    "progress": result_data.get("progress", {}),
                                    "stream": {
                                        "a": stream.get("a", ""),
                                        "b": stream.get("b", ""),
                                        "stage": stage,
                                        # 当前阶段自己的正文，前端直接按 stage 取，不用长度猜
                                        "text": slots.get(stage, "") if slots else (stream.get("a") or ""),
                                    }})
            else:
                # 任务不存在，返回失败
                return jsonify({"status": "失败", "error": "任务不存在"}), 404
    except Exception as e:
        logger.error(f"检查报告状态出错: {str(e)}")
        return jsonify({"status": "失败", "error": str(e)}), 500

@app.route("/ask_question", methods=["POST"])
def ask_question():
    """处理关于报告的问题 - 使用LLM联网问答"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401

    try:
        data = request.get_json(silent=True) or {}
        question = data.get('question', '').strip()
        stock_code = data.get('stock_code', '').strip()
        stock_name = data.get('stock_name', '').strip()
        conversation_history = data.get('conversation_history', [])

        if not question or not stock_code:
            return jsonify({'error': '缺少必要参数'}), 400

        logger.info(f"收到问答请求: {stock_code}_{stock_name}, question={question[:50]}...")

        report_path = find_report_path(get_report_filename(stock_code, stock_name, data.get('report_type', '股票分析报告')))
        if not report_path.is_file():
            return jsonify({'error': '报告不存在，请先生成报告'}), 404
        report_filename = report_path.name

        # 读取报告内容
        report_content = report_path.read_text(encoding='utf-8')
        
        logger.info(f"找到报告文件: {report_filename}, 长度={len(report_content)}")

        # 调用学弟的问答系统
        result = answer_user_question(
            question=question,
            report_filename=report_filename,
            report_content=report_content,
            conversation_history=conversation_history
        )
        
        logger.info(f"问答完成: fallback_mode={result.get('fallback_mode', 'none')}")

        return jsonify({
            'answer': result['answer'],
            'used_report': result['used_report'],
            'source': result['source'],
            'fallback_mode': result.get('fallback_mode', 'none'),
            'stock_code': result.get('stock_code', stock_code),
            'stock_name': result.get('stock_name', stock_name)
        })

    except Exception as e:
        logger.exception(f"问答失败: {str(e)}")
        return jsonify({
            'error': str(e),
            'fallback_answer': '抱歉，问答系统暂时不可用，请稍后重试。'
        }), 500
@app.route("/task_status/<task_id>", methods=["GET"])
def task_status(task_id):
    with app.app_context():
        task = db.session.get(Task, task_id)
        if not task or task.user_id != session['user_id']:
            logger.warning(f"请求的任务不存在: {task_id}")
            return jsonify({"error": "任务不存在"}), 404

        logger.debug(f"任务状态: {task_id} - {task.status}")
        if task.status == "完成" and task.result:
            try:
                result = json.loads(task.result)
                return jsonify({"status": task.status, "result": result})
            except json.JSONDecodeError:
                logger.error(f"任务结果JSON解析错误: {task_id}")
                return jsonify({"status": "失败", "error": "处理结果格式错误"})
        elif task.status == "失败":
            error_message = "处理请求失败，请重试"
            if task.result:
                try:
                    result = json.loads(task.result)
                    if "error" in result:
                        error_message = result["error"]
                except:
                    pass

            return jsonify({"status": task.status, "error": error_message})

        return jsonify({"status": task.status})


# 处理问题（使用Multi-Agent框架或本地模拟）
def report():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template("report.html")


# 在app.py中检查端口绑定是否正确


@app.route("/generate_report_stream", methods=["POST"])
def generate_report_stream():
    """流式生成分析报告 - 实时推送进度"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401

    try:
        data = request.get_json(silent=True) or {}
        stock_code = data.get('stock_code', '').strip()
        stock_name = data.get('stock_name', '').strip() or data.get('company_name', '').strip()
        report_type = data.get('report_type', '股票分析报告').strip()
        force_regenerate = data.get('force_regenerate', False)

        if not stock_code or not stock_name:
            return jsonify({'error': '缺少必要参数'}), 400

        logger.info(f"开始流式生成报告: {stock_code}_{stock_name}")

        def generate():
            """真正的SSE流式生成器 - 实时推送"""
            import json
            import queue
            import threading
            
            event_queue = queue.Queue()
            exception_holder = [None]
            
            def status_callback(status: str, details: dict = None):
                """进度回调 - 立即放入队列"""
                event_data = {
                    'status': status,
                    'details': details or {}
                }
                event_queue.put(event_data)

            def stream_callback(event: str, details: dict = None):
                event_queue.put({'event': event, 'details': details or {}})
            
            def worker():
                """后台线程执行报告生成"""
                try:
                    generation_result = generate_debated_report(
                        stock_code=stock_code,
                        stock_name=stock_name,
                        report_type=report_type,
                        status_callback=status_callback,
                        stream_callback=stream_callback,
                        force_refresh=force_regenerate
                    )
                    # 推送最终结果
                    final_data = {
                        'status': 'completed',
                        'result': {
                            'filename': generation_result['filename'],
                            'report_path': generation_result['report_path'],
                            'winner': generation_result.get('winner'),
                            'final_score': generation_result.get('final_score', {}),
                            'sector': generation_result.get('sector', ''),
                            'analysis_date': generation_result.get('analysis_date', ''),
                            'report_slug': report_type_slug(report_type)
                        }
                    }
                    event_queue.put(final_data)
                except Exception as e:
                    exception_holder[0] = e
                    event_queue.put({'status': 'error', 'error': str(e)})
                finally:
                    event_queue.put(None)  # 结束标记
            
            # 启动后台线程
            thread = threading.Thread(target=worker)
            thread.daemon = True
            thread.start()
            
            # 主线程持续从队列读取并推送
            while True:
                try:
                    event = event_queue.get(timeout=300)  # 5分钟超时
                    if event is None:  # 结束标记
                        break
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    # 超时，发送心跳
                    yield "data: {\"status\": \"heartbeat\"}\n\n"
            
            if exception_holder[0]:
                logger.exception(f"流式报告生成失败: {exception_holder[0]}")

        return Response(
            stream_with_context(generate()),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no'
            }
        )

    except Exception as e:
        logger.exception(f"流式报告生成失败: {str(e)}")
        return jsonify({'error': str(e)}), 500


@app.route("/ask_question_stream", methods=["POST"])
def ask_question_stream():
    """流式问答 - 实时推送答案"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401

    try:
        data = request.get_json(silent=True) or {}
        question = data.get('question', '').strip()
        stock_code = data.get('stock_code', '').strip()
        stock_name = data.get('stock_name', '').strip()
        conversation_history = data.get('conversation_history', [])

        if not question or not stock_code:
            return jsonify({'error': '缺少必要参数'}), 400

        logger.info(f"收到流式问答请求: {stock_code}_{stock_name}, question={question[:50]}...")

        def generate():
            """真正的SSE流式生成器 - 实时推送"""
            import json
            import queue
            import threading
            from pathlib import Path
            
            event_queue = queue.Queue()
            exception_holder = [None]
            
            def stream_callback(event: str, details: dict = None):
                """流式回调 - 立即放入队列"""
                event_data = {
                    'event': event,
                    'details': details or {}
                }
                event_queue.put(event_data)
            
            def worker():
                """后台线程执行问答"""
                try:
                    report_path = find_report_path(get_report_filename(stock_code, stock_name, data.get('report_type', '股票分析报告')))
                    if not report_path.is_file():
                        event_queue.put({'status': 'error', 'error': '报告不存在，请先生成报告'})
                        return
                    report_filename = report_path.name

                    # 读取报告内容
                    report_content = report_path.read_text(encoding='utf-8')
                    
                    # 调用问答系统
                    result = answer_user_question(
                        question=question,
                        report_filename=report_filename,
                        report_content=report_content,
                        conversation_history=conversation_history,
                        stream_callback=stream_callback
                    )
                    
                    # 推送最终结果
                    final_data = {
                        'status': 'completed',
                        'answer': result['answer'],
                        'used_report': result['used_report'],
                        'source': result['source'],
                        'fallback_mode': result.get('fallback_mode', 'none'),
                        'stock_code': result.get('stock_code', stock_code),
                        'stock_name': result.get('stock_name', stock_name)
                    }
                    event_queue.put(final_data)
                    
                except Exception as e:
                    exception_holder[0] = e
                    event_queue.put({'status': 'error', 'error': str(e)})
                finally:
                    event_queue.put(None)  # 结束标记
            
            # 启动后台线程
            thread = threading.Thread(target=worker)
            thread.daemon = True
            thread.start()
            
            # 主线程持续从队列读取并推送
            while True:
                try:
                    event = event_queue.get(timeout=180)  # 3分钟超时
                    if event is None:  # 结束标记
                        break
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    # 超时，发送心跳
                    yield "data: {\"status\": \"heartbeat\"}\n\n"
            
            if exception_holder[0]:
                logger.exception(f"流式问答失败: {exception_holder[0]}")

        return Response(
            stream_with_context(generate()),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no'
            }
        )

    except Exception as e:
        logger.exception(f"流式问答失败: {str(e)}")
        return jsonify({'error': str(e)}), 500


@app.route("/api/search_stocks")
def api_search_stocks():
    """搜索股票 — 支持代码或名称模糊匹配"""
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"results": []})
    try:
        results = search_stocks(query)
        return jsonify({"results": results})
    except Exception as e:
        logger.exception(f"股票搜索失败: {e}")
        return jsonify({"error": str(e)}), 500




# ---------------------------------------------------------------------------
# 动态页面数据接口
# ---------------------------------------------------------------------------

@app.route("/api/stock_notices")
def api_stock_notices():
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    code = request.args.get('code', '').strip()
    name = request.args.get('name', '').strip()
    if not code:
        return jsonify({'error': '缺少股票代码'}), 400
    try:
        data = fetch_stock_notices(code)
        return jsonify(data)
    except Exception as exc:
        logger.warning("公告接口失败 %s: %s", code, exc)
        return jsonify({'records': [], 'generated_at': '', 'error': '公告数据暂时无法获取'}), 502


@app.route("/api/stock_research")
def api_stock_research():
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    code = request.args.get('code', '').strip()
    if not code:
        return jsonify({'error': '缺少股票代码'}), 400
    try:
        data = fetch_stock_research_reports(code)
        return jsonify(data)
    except Exception as exc:
        logger.warning("研报接口失败 %s: %s", code, exc)
        return jsonify({'records': [], 'rating_summary': {}, 'total': 0, 'generated_at': '',
                        'error': '研报数据暂时无法获取'}), 502


@app.route("/api/macro_snapshot")
def api_macro_snapshot():
    """宏观指标快照，报告生成的同一份数据，可供页面单独查看。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    try:
        data = fetch_macro_snapshot(force=request.args.get('refresh') == '1')
        return jsonify(data)
    except Exception as exc:
        logger.warning("宏观接口失败: %s", exc)
        return jsonify({'indicators': [], 'available_count': 0, 'error': '宏观数据暂时无法获取'}), 502


@app.route("/api/industry_board")
def api_industry_board():
    """同花顺行业板块当日行情，可指定行业名做匹配。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    industry = request.args.get('industry', '').strip()
    try:
        data = fetch_industry_board_snapshot(industry, force=request.args.get('refresh') == '1')
        return jsonify(data)
    except Exception as exc:
        logger.warning("行业板块接口失败: %s", exc)
        return jsonify({'boards': [], 'matched': None, 'error': '行业板块数据暂时无法获取'}), 502


@app.route("/api/stock_news")
def api_stock_news():
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    code = request.args.get('code', '').strip()
    name = request.args.get('name', '').strip()
    if not code or not name:
        return jsonify({'error': '缺少参数'}), 400
    try:
        data = fetch_stock_news(name, code)
        return jsonify(data)
    except Exception as exc:
        logger.warning("新闻接口失败 %s: %s", name, exc)
        return jsonify({'records': [], 'generated_at': '', 'error': '新闻数据暂时无法获取'}), 502


@app.route("/api/financial_timeline")
def api_financial_timeline():
    """公司体检：多期财务指标序列。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    code = request.args.get('code', '').strip()
    if not code:
        return jsonify({'error': '缺少股票代码'}), 400
    force = request.args.get('refresh') == '1'
    try:
        data = fetch_financial_timeline(code, force=force)
        return jsonify(data)
    except Exception as exc:
        logger.warning("财务序列接口失败 %s: %s", code, exc)
        return jsonify({'periods': [], 'latest_period': '', 'error': '财务数据暂时无法获取'}), 502


@app.route("/api/watch_updates")
def api_watch_updates():
    """关注标的的近期变化：近 30 天公告数量与最新一条公告。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    codes = request.args.get('codes', '').strip()
    if not codes:
        return jsonify({'updates': []})
    names = request.args.get('names', '').strip().split(',')
    results = []
    cutoff = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    for index, code in enumerate(codes.split(',')[:8]):
        name = names[index] if index < len(names) else ''
        try:
            data = fetch_stock_notices(code)
            records = data.get('records', [])
            recent = [r for r in records if (r.get('date') or '') >= cutoff]
            results.append({
                'code': code,
                'name': name,
                'recent_count': len(recent),
                'latest': recent[0] if recent else None,
            })
        except Exception as exc:
            logger.warning("关注标的更新失败 %s: %s", code, exc)
            # 标出失败，避免前端把"抓取失败"显示成"无更新"
            results.append({'code': code, 'name': name, 'recent_count': 0, 'latest': None, 'error': True})
    return jsonify({'updates': results})


def call_model(prompt: str, max_tokens: int = 900) -> str:
    """调用当前配置的模型，返回纯文本结果。"""
    cfg = get_llm_config()
    import urllib.request as _req
    payload = json.dumps({
        "model": cfg["default_model"],
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
    }, ensure_ascii=False).encode("utf-8")
    req = _req.Request(
        cfg["api_url"],
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    with _req.urlopen(req, timeout=90) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    return result["choices"][0]["message"]["content"]


@app.route("/api/news_analysis", methods=["POST"])
def api_news_analysis():
    """用 AI 对公告标题+新闻摘要做简短的热点分析。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    body = request.get_json(silent=True) or {}
    stock_name = body.get('stock_name', '').strip()
    notices = body.get('notices', [])   # list of {title, type, date}
    news = body.get('news', [])         # list of {title, time}
    research = body.get('research', []) # list of {title, institution, rating, date}
    if not stock_name:
        return jsonify({'error': '缺少公司名称'}), 400

    notice_lines = '\n'.join(
        f"[{r.get('date','')}] [{r.get('type','')}] {r.get('title','')}"
        for r in notices[:20]
    )
    news_lines = '\n'.join(
        f"[{r.get('time','')[:10]}] {r.get('title','')}"
        for r in news[:10]
    )
    research_lines = '\n'.join(
        f"[{r.get('date','')}] {r.get('institution','')} {r.get('rating','')} · {r.get('title','')}"
        for r in research[:15]
    )

    prompt = f"""你是一名 A 股研究助理，请根据以下{stock_name}的近期公告、新闻和券商研报，用 3–5 段简明中文分析：
1. 近期最值得关注的公司动向是什么
2. 市场和机构对该股的整体态度
3. 需要持续跟踪的核心指标或事件

只分析已有内容，不要编造信息。

【公司公告（最近）】
{notice_lines or '暂无'}

【市场新闻】
{news_lines or '暂无'}

【券商研报】
{research_lines or '暂无'}"""

    try:
        text = call_model(prompt, max_tokens=800)
        return jsonify({"analysis": text})
    except Exception as exc:
        logger.warning("新闻 AI 分析失败: %s", exc)
        return jsonify({'error': '分析生成失败，请稍后重试。'}), 500


@app.route("/api/page_assistant", methods=["POST"])
def api_page_assistant():
    """页面内的浮动助手：基于当前页面内容回答用户提问，支持划词提问。"""
    if 'user_id' not in session:
        return jsonify({'error': '未登录'}), 401
    body = request.get_json(silent=True) or {}
    question = (body.get('question') or '').strip()
    context = (body.get('context') or '').strip()
    selection = (body.get('selection') or '').strip()
    page = (body.get('page') or '').strip()
    history = body.get('history') or []

    if not question:
        return jsonify({'error': '请输入问题'}), 400

    page_hint = {
        'pulse': '公司动态页（公告、新闻、券商研报）',
        'health': '公司体检页（财务指标与同业对比）',
        'peers': '公司对比页（行情相对表现）',
        'research': '研究报告阅读页',
    }.get(page, '研究页面')

    parts = [f"你是 FinSight 的研究助手，用户正在查看{page_hint}。"]
    if context:
        parts.append(f"【页面数据】\n{context[:4000]}")
    if selection:
        parts.append(f"【用户选中的原文】\n{selection[:1200]}")
    if history:
        recent = history[-6:]
        lines = []
        for item in recent:
            role = '用户' if item.get('role') == 'user' else '助手'
            lines.append(f"{role}：{str(item.get('content', ''))[:500]}")
        parts.append("【对话上下文】\n" + "\n".join(lines))
    parts.append(f"【问题】\n{question}")
    parts.append("请用简洁的中文回答，紧扣页面已有数据；数据不足时直接说明缺少什么，不要编造数字。")

    try:
        answer = call_model("\n\n".join(parts), max_tokens=900)
        return jsonify({"answer": answer})
    except Exception as exc:
        logger.warning("页面助手回答失败: %s", exc)
        return jsonify({'error': str(exc)}), 500


if __name__ == "__main__":
    from waitress import serve
    host = os.getenv("FLASK_HOST", "127.0.0.1")
    port = int(os.getenv("FLASK_PORT", "5230"))
    logger.info("服务启动：http://%s:%s", host, port)
    serve(app, host=host, port=port)
