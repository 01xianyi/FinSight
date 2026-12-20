# FinSight · A 股智能研报助手

FinSight 把 A 股公司研究组织在同一个工作台里。输入股票代码或公司名称，即可查看财务趋势、对比同行、跟踪公告，并生成一份覆盖行业、财务、交易表现与风险的公司研报。阅读时可以选中原文追问、记录笔记，或将两份报告并排对照。

## 研报如何生成

1. **采集数据**：通过 AkShare 等接口获取行情、财务指标、公告、券商研报和宏观行业数据，页面逐项显示进度和缓存状态。
2. **独立起草**：财务分析师与行业策略师从不同角度撰写初稿。两个角色可以使用同一个模型，也可以分别指定模型。
3. **交叉修订**：评审员分别为两份初稿评分。两个角色结合评语和对方的分析修订，再次评审后，系统保存得分较高的稿件和评审记录。
4. **延伸研究**：报告库支持检索、收藏、对照、删除和 Markdown 导出。公司体检展示五个维度的得分依据，公司对比按共同交易日计算相对收益和最大回撤。

## 本地运行

使用 Python 3.10 或更高版本，推荐 Python 3.12。后端使用 Flask、SQLite 和 Waitress，前端使用 Jinja 与原生 JavaScript，无需前端构建或本地 GPU。

```bash
git clone https://github.com/01xianyi/FinSight.git
cd FinSight
python -m venv .venv
```

激活虚拟环境：Windows PowerShell 执行 `.\.venv\Scripts\Activate.ps1`，macOS 或 Linux 执行 `source .venv/bin/activate`。随后安装依赖：

```bash
python -m pip install -r requirements.txt
```

在项目根目录新建本地 `.env` 文件。使用默认接口时，填写自己的 `ZHIPU_API_KEY`；使用其他兼容 Chat Completions 的服务时，同时修改完整请求地址和模型名称。

```dotenv
ZHIPU_API_URL=https://api.deepseek.com/v1/chat/completions
ZHIPU_API_KEY=
ZHIPU_MODEL=deepseek-flash
```

```bash
python -X utf8 app.py
```

打开 [http://127.0.0.1:5230](http://127.0.0.1:5230)，点击「创建研究空间」注册并登录。Windows 用户安装依赖后也可以双击 `start-local.cmd`。首次启动会自动建表并生成本地会话密钥。未配置模型密钥时可以启动、注册和浏览数据；完整研报生成和 AI 问答需要可用的模型服务。

## 配置与存储

| 可选变量 | 用途 |
| --- | --- |
| `GENERATOR_A_MODEL`、`GENERATOR_B_MODEL`、`JUDGE_MODEL` | 分别指定两个写作角色和评审角色的模型，留空时沿用 `ZHIPU_MODEL` |
| `FLASK_HOST`、`FLASK_PORT` | 默认监听 `127.0.0.1:5230` |
| `FIN_REPORT_HOME` | 指定存放 `result/` 的父目录，默认为项目根目录 |
| `EASTMONEY_SEARCH_TOKEN` | 东方财富候选证券查询的可选令牌 |

`instance/` 保存本地数据库和会话密钥，`cache/` 保存行情与财务缓存，`result/` 保存报告和评审记录。笔记、关注列表与收藏保存在当前浏览器中。`.env` 和运行目录均由 Git 忽略。

## 测试

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Python 测试使用临时数据库和报告目录。浏览器测试另需 Node.js 18+、Chrome 和正在运行的测试实例。执行 `npm ci` 后，运行 `npm run test:tools` 和 `npm run test:company` 可验证工作台、报告删除、公司对比及财务页面。测试会在目标实例注册临时账号，可通过 `FIN_REPORT_TEST_URL` 指定地址。其余浏览器脚本还会使用已有报告、股票搜索或财务数据。

## 许可证

项目代码采用 [MIT 许可证](LICENSE)。随前端分发的 [Marked](static/vendor/marked.LICENSE) 和 [DOMPurify](static/vendor/dompurify.LICENSE) 保留各自的许可证。
