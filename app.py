"""
财报智能问数助手 - 可交互 Web 界面
启动：python app.py
访问：http://localhost:8080
"""
import math
import os, re, json, base64, sqlite3, uuid
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
import pandas as pd
from flask import Flask, request, jsonify, Response
from openai import OpenAI

# ── 路径 ──────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DB_PATH    = os.path.join(BASE_DIR, "result", "financial.db")
RESULT_DIR = os.path.join(BASE_DIR, "result")
os.makedirs(RESULT_DIR, exist_ok=True)

LLM_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
LLM_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
LLM_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()

app = Flask(__name__)

# ── 会话历史（内存，重启清空） ───────────────────────
sessions: dict[str, list] = {}

# ── 中文字体 ──────────────────────────────────────────
def set_chinese_font():
    for f in ['/System/Library/Fonts/PingFang.ttc',
              '/System/Library/Fonts/STHeiti Light.ttc']:
        if os.path.exists(f):
            prop = fm.FontProperties(fname=f)
            plt.rcParams['font.family'] = prop.get_name()
            return prop
    plt.rcParams['font.sans-serif'] = ['Arial Unicode MS', 'SimHei']
    plt.rcParams['axes.unicode_minus'] = False
    return None

FONT_PROP = set_chinese_font()

def safe_chart_title(title: str) -> str:
    text = str(title or "").strip()
    if not text:
        return "Financial Chart"
    if FONT_PROP:
        return text
    # Linux 云环境可能没有中文字体，避免图表标题乱码
    return text if text.isascii() else "Financial Chart"

def sanitize_json_value(value):
    if value is None:
        return None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (list, tuple)):
        return [sanitize_json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: sanitize_json_value(v) for k, v in value.items()}
    return value

def dataframe_records_for_json(df):
    if df is None or df.empty:
        return None
    safe_df = df.astype(object).where(pd.notna(df), None)
    return sanitize_json_value(safe_df.to_dict('records'))

# ── DB Schema ─────────────────────────────────────────
DB_SCHEMA = """
数据库包含4张表，所有金额单位为【万元】，百分比为数值（12.5代表12.5%）：

【core_performance_indicators_sheet】核心业绩指标表
字段：stock_code, stock_abbr, eps, total_operating_revenue, operating_revenue_yoy_growth,
  net_profit_10k_yuan, net_profit_yoy_growth, net_asset_per_share, roe,
  net_profit_excl_non_recurring, gross_profit_margin, net_profit_margin,
  report_period(如2025Q3), report_year

【balance_sheet】资产负债表
字段：stock_code, stock_abbr, asset_cash_and_cash_equivalents, asset_accounts_receivable,
  asset_inventory, asset_trading_financial_assets, asset_construction_in_progress,
  asset_total_assets, liability_accounts_payable, liability_contract_liabilities,
  liability_short_term_loans, liability_total_liabilities, asset_liability_ratio,
  equity_unappropriated_profit, equity_total_equity, report_period, report_year

【income_sheet】利润表
字段：stock_code, stock_abbr, net_profit, net_profit_yoy_growth,
  total_operating_revenue, operating_expense_cost_of_sales, operating_expense_selling_expenses,
  operating_expense_administrative_expenses, operating_expense_financial_expenses,
  operating_expense_rnd_expenses, operating_expense_taxes_and_surcharges,
  total_operating_expenses, operating_profit, total_profit, other_income,
  asset_impairment_loss, credit_impairment_loss, report_period, report_year

【cash_flow_sheet】现金流量表
字段：stock_code, stock_abbr, net_cash_flow, operating_cf_net_amount,
  operating_cf_cash_from_sales, investing_cf_net_amount, financing_cf_net_amount,
  financing_cf_cash_from_borrowing, financing_cf_cash_for_debt_repayment,
  report_period, report_year

报告期格式：YYYYQ1 YYYYHY YYYYQ3 YYYYFY
数据库中的公司：金花股份(600080)、华润三九(000999)
"""

SYSTEM_PROMPT = """你是专业的上市公司财报智能分析助手。

数据库信息：
""" + DB_SCHEMA + """

你的职责：
1. 理解用户查询意图，生成准确的SQLite SQL语句
2. 当意图模糊或缺少关键信息时，主动追问
3. 根据查询结果给出专业的数据分析结论
4. 判断是否需要可视化，以及使用什么图表类型

回答格式（严格JSON）：
{
  "intent": "数据基本查询|数据统计分析|意图模糊|无需查询",
  "need_clarification": true/false,
  "clarification_question": "如需澄清时的追问",
  "sql": "SELECT语句（无需查询时为null）",
  "chart_type": "line|bar|pie|table|none",
  "analysis_template": "分析结论模板"
}

规则：
- 意图模糊或缺少报告期时，先追问，不生成SQL
- 涉及趋势/变化时用折线图，比较多个公司/科目用柱状图，占比用饼图，详细数据用表格
- SQL只查询数据库中存在的字段
- 如问"近几年"，查询2022年至今所有可用数据
- report_period格式严格匹配：2025Q3、2024FY、2023HY等
"""

# ── SQL执行 ───────────────────────────────────────────
def execute_sql(sql):
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query(sql, conn)
        conn.close()
        return df, None
    except Exception as e:
        return None, str(e)

# ── 生成图表（返回 base64） ───────────────────────────
def generate_chart_b64(df, chart_type, title):
    if df is None or df.empty or chart_type == 'none':
        return None
    try:
        fig, ax = plt.subplots(figsize=(9, 5))
        fp = FONT_PROP

        def txt(s): return str(s)

        if chart_type == 'line' and len(df.columns) >= 2:
            x_col = df.columns[0]
            for yc in df.columns[1:]:
                vals = pd.to_numeric(df[yc], errors='coerce')
                ax.plot(df[x_col].astype(str), vals, marker='o', label=txt(yc))
                for xi, yi in enumerate(vals):
                    if pd.notna(yi):
                        ax.annotate(f'{yi:.1f}', (xi, yi),
                                    textcoords='offset points', xytext=(0,8),
                                    ha='center', fontsize=8, fontproperties=fp)
            ax.set_xlabel(txt(x_col), fontproperties=fp)
            ax.legend(prop=fp)
            ax.grid(True, alpha=0.3)

        elif chart_type == 'bar' and len(df.columns) >= 2:
            x_col = df.columns[0]
            y_cols = df.columns[1:]
            x = range(len(df))
            width = 0.8 / len(y_cols)
            for i, yc in enumerate(y_cols):
                vals = pd.to_numeric(df[yc], errors='coerce')
                offset = (i - len(y_cols)/2 + 0.5) * width
                bars = ax.bar([xi + offset for xi in x], vals, width, label=txt(yc))
                for bar in bars:
                    h = bar.get_height()
                    if pd.notna(h):
                        ax.text(bar.get_x() + bar.get_width()/2, h,
                                f'{h:.1f}', ha='center', va='bottom',
                                fontsize=7, fontproperties=fp)
            ax.set_xticks(list(x))
            ax.set_xticklabels([txt(v) for v in df[x_col]],
                               rotation=30, ha='right', fontproperties=fp)
            ax.legend(prop=fp)
            ax.grid(True, alpha=0.3, axis='y')

        elif chart_type == 'pie' and len(df.columns) >= 2:
            labels = df.iloc[:, 0].astype(str).tolist()
            vals = pd.to_numeric(df.iloc[:, 1], errors='coerce').fillna(0)
            ax.pie(vals, labels=labels, autopct='%1.1f%%',
                   textprops={'fontproperties': fp} if fp else {})

        else:  # table
            ax.axis('off')
            col_labels = [txt(c) for c in df.columns]
            cell_data = [[str(v) for v in row] for row in df.values]
            tbl = ax.table(cellText=cell_data, colLabels=col_labels,
                           loc='center', cellLoc='center')
            tbl.auto_set_font_size(False)
            tbl.set_fontsize(9)
            tbl.scale(1.2, 1.6)
            if fp:
                for cell in tbl.get_celld().values():
                    cell.get_text().set_fontproperties(fp)

        display_title = safe_chart_title(title)
        if fp:
            ax.set_title(display_title, fontproperties=fp, fontsize=13, pad=12)
            for label in ax.get_xticklabels() + ax.get_yticklabels():
                label.set_fontproperties(fp)
        else:
            ax.set_title(display_title, fontsize=13)

        plt.tight_layout()

        import io
        buf = io.BytesIO()
        plt.savefig(buf, format='png', dpi=130, bbox_inches='tight')
        plt.close()
        buf.seek(0)
        return base64.b64encode(buf.read()).decode()
    except Exception as e:
        plt.close()
        return None

# ── LLM 调用 ──────────────────────────────────────────
def get_llm_client():
    if not LLM_API_KEY:
        raise RuntimeError(
            "未配置 DEEPSEEK_API_KEY 环境变量，无法调用大模型。"
        )
    return OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)

def llm_plan(messages):
    client = get_llm_client()
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=messages,
        max_tokens=800,
        temperature=0,
        response_format={"type": "json_object"}
    )
    return json.loads(resp.choices[0].message.content)

def llm_analyze(question, sql, df_str):
    prompt = f"""用户问题：{question}
执行的SQL：{sql}
查询结果：
{df_str}

请生成专业的数据分析结论（150字以内），直接引用具体数字，指出关键趋势，语言简洁专业。
只返回分析文字。"""
    client = get_llm_client()
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=300,
        temperature=0.3
    )
    return resp.choices[0].message.content.strip()

# ── 核心处理函数 ──────────────────────────────────────
def process_chat(question, history):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history)
    messages.append({"role": "user", "content": question})

    try:
        plan = llm_plan(messages)
    except Exception as e:
        return {"answer": f"分析失败：{e}", "sql": None, "chart_b64": None}

    intent        = plan.get('intent', '')
    need_clarify  = plan.get('need_clarification', False)
    sql           = plan.get('sql')
    chart_type    = plan.get('chart_type', 'none')

    # 需要澄清
    if need_clarify or intent == '意图模糊':
        clarify = plan.get('clarification_question', '请提供更多信息')
        history.extend([{"role": "user", "content": question},
                        {"role": "assistant", "content": clarify}])
        return {"answer": clarify, "sql": None, "chart_b64": None}

    # 无SQL
    if not sql or sql.strip().lower() == 'null':
        answer = plan.get('analysis_template', '暂无数据')
        history.extend([{"role": "user", "content": question},
                        {"role": "assistant", "content": answer}])
        return {"answer": answer, "sql": None, "chart_b64": None}

    # 执行SQL
    df, err = execute_sql(sql)
    if err:
        fix_msg = messages + [
            {"role": "assistant", "content": json.dumps(plan, ensure_ascii=False)},
            {"role": "user", "content": f"SQL执行报错：{err}，请修复SQL并重新返回JSON"}
        ]
        try:
            plan2 = llm_plan(fix_msg)
            sql = plan2.get('sql', sql)
            chart_type = plan2.get('chart_type', chart_type)
            df, err2 = execute_sql(sql)
            if err2:
                answer = f"查询执行失败：{err2}"
                history.extend([{"role": "user", "content": question},
                                {"role": "assistant", "content": answer}])
                return {"answer": answer, "sql": sql, "chart_b64": None}
        except:
            answer = f"查询执行失败：{err}"
            history.extend([{"role": "user", "content": question},
                            {"role": "assistant", "content": answer}])
            return {"answer": answer, "sql": sql, "chart_b64": None}

    # 生成图表
    chart_b64 = None
    if df is not None and not df.empty:
        if chart_type not in ('none', 'table'):
            chart_b64 = generate_chart_b64(df, chart_type, question[:30])
        if chart_b64 is None and len(df) <= 20:
            chart_b64 = generate_chart_b64(df, 'table', question[:30])

    # 生成分析结论
    df_str = df.to_string(index=False) if df is not None and not df.empty else "无数据"
    answer = llm_analyze(question, sql, df_str)

    history.extend([{"role": "user", "content": question},
                    {"role": "assistant", "content": f"SQL: {sql}\n结论: {answer}"}])

    return {"answer": answer, "sql": sql, "chart_b64": chart_b64,
            "table": dataframe_records_for_json(df),
            "columns": list(df.columns) if df is not None and not df.empty else None}

# ── 路由 ──────────────────────────────────────────────
@app.route('/')
def index():
    return HTML_PAGE

@app.route('/api/chat', methods=['POST'])
def chat():
    data     = request.json
    question = data.get('question', '').strip()
    sid      = data.get('session_id', 'default')
    if not question:
        return jsonify({"error": "empty question"}), 400
    if sid not in sessions:
        sessions[sid] = []
    result = process_chat(question, sessions[sid])
    return jsonify(result)

@app.route('/api/reset', methods=['POST'])
def reset():
    data = request.json
    sid  = data.get('session_id', 'default')
    sessions[sid] = []
    return jsonify({"ok": True})

@app.route('/api/schema')
def schema():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT stock_abbr, report_period, total_operating_revenue, net_profit FROM income_sheet ORDER BY stock_abbr, report_period")
    rows = c.fetchall()
    conn.close()
    return jsonify(rows)

# ── 前端 HTML ─────────────────────────────────────────
HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>财报智能问数助手</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
       background: #f0f2f5; min-height: 100vh; display: flex; flex-direction: column; }

/* 顶栏 */
.topbar { background: linear-gradient(135deg,#1a3c6e,#2e6bc4);
          color:#fff; padding:14px 24px; display:flex; align-items:center;
          justify-content:space-between; box-shadow:0 2px 8px rgba(0,0,0,.2); }
.topbar h1 { font-size:18px; font-weight:600; letter-spacing:.5px; }
.topbar .subtitle { font-size:12px; opacity:.75; margin-top:2px; }
.reset-btn { background:rgba(255,255,255,.15); border:1px solid rgba(255,255,255,.3);
             color:#fff; padding:6px 14px; border-radius:6px; cursor:pointer;
             font-size:13px; transition:.2s; }
.reset-btn:hover { background:rgba(255,255,255,.25); }

/* 主体 */
.main { display:flex; flex:1; gap:0; max-width:1400px; margin:0 auto;
        width:100%; padding:16px; gap:16px; }

/* 侧边快捷问题 */
.sidebar { width:220px; flex-shrink:0; }
.sidebar h3 { font-size:13px; color:#666; margin-bottom:10px;
              padding-left:4px; font-weight:600; }
.quick-item { background:#fff; border-radius:10px; padding:10px 12px;
              margin-bottom:8px; cursor:pointer; font-size:13px; color:#333;
              border:1px solid #e8e8e8; transition:.15s; line-height:1.4; }
.quick-item:hover { border-color:#2e6bc4; color:#2e6bc4;
                    box-shadow:0 2px 8px rgba(46,107,196,.15); }

/* 聊天区 */
.chat-wrap { flex:1; display:flex; flex-direction:column; min-width:0; }
.chat-box { flex:1; background:#fff; border-radius:14px; padding:20px;
            overflow-y:auto; display:flex; flex-direction:column; gap:16px;
            border:1px solid #e8e8e8; min-height:400px; max-height:calc(100vh - 200px); }

/* 消息气泡 */
.msg { display:flex; gap:10px; align-items:flex-start; }
.msg.user { flex-direction:row-reverse; }
.avatar { width:34px; height:34px; border-radius:50%; flex-shrink:0;
          display:flex; align-items:center; justify-content:center;
          font-size:14px; font-weight:700; }
.avatar.bot { background:linear-gradient(135deg,#1a3c6e,#2e6bc4); color:#fff; }
.avatar.user { background:linear-gradient(135deg,#f093fb,#f5576c); color:#fff; }
.bubble { max-width:72%; border-radius:14px; padding:12px 16px;
          font-size:14px; line-height:1.65; }
.bubble.bot { background:#f5f7fb; border:1px solid #e8ecf4; color:#222; }
.bubble.user { background:linear-gradient(135deg,#2e6bc4,#1a9be6); color:#fff; }

/* SQL 展开 */
.sql-toggle { font-size:12px; color:#888; cursor:pointer; margin-top:8px;
              display:inline-flex; align-items:center; gap:4px; user-select:none; }
.sql-toggle:hover { color:#2e6bc4; }
.sql-block { background:#1e1e2e; color:#cdd6f4; border-radius:8px;
             padding:10px 14px; font-family:monospace; font-size:12px;
             margin-top:6px; overflow-x:auto; white-space:pre; line-height:1.6;
             display:none; }

/* 图表 */
.chart-img { margin-top:10px; border-radius:10px; max-width:100%;
             cursor:zoom-in; border:1px solid #eee;
             transition:box-shadow .2s; }
.chart-img:hover { box-shadow:0 4px 20px rgba(0,0,0,.15); }

/* 表格 */
.result-table { width:100%; margin-top:10px; border-collapse:collapse;
                font-size:12.5px; }
.result-table th { background:#2e6bc4; color:#fff; padding:6px 10px;
                   text-align:left; font-weight:500; }
.result-table td { padding:5px 10px; border-bottom:1px solid #f0f0f0; color:#333; }
.result-table tr:hover td { background:#f5f8ff; }

/* 加载 */
.typing { display:flex; align-items:center; gap:5px; padding:10px 14px; }
.dot { width:7px; height:7px; border-radius:50%; background:#aaa;
       animation:bounce .9s infinite; }
.dot:nth-child(2) { animation-delay:.15s; }
.dot:nth-child(3) { animation-delay:.30s; }
@keyframes bounce { 0%,80%,100%{transform:translateY(0)} 40%{transform:translateY(-8px)} }

/* 输入区 */
.input-area { margin-top:12px; display:flex; gap:10px; }
.input-wrap { flex:1; background:#fff; border-radius:12px; border:1px solid #dde3ee;
              padding:10px 14px; display:flex; align-items:flex-end; gap:8px;
              transition:.2s; box-shadow:0 1px 6px rgba(0,0,0,.06); }
.input-wrap:focus-within { border-color:#2e6bc4; box-shadow:0 0 0 3px rgba(46,107,196,.12); }
textarea { flex:1; border:none; outline:none; resize:none; font-size:14px;
           font-family:inherit; line-height:1.5; max-height:120px; background:transparent; }
.send-btn { background:linear-gradient(135deg,#2e6bc4,#1a9be6); color:#fff;
            border:none; border-radius:9px; width:38px; height:38px;
            cursor:pointer; display:flex; align-items:center; justify-content:center;
            font-size:16px; transition:.2s; flex-shrink:0; }
.send-btn:hover { transform:scale(1.05); }
.send-btn:disabled { opacity:.5; cursor:not-allowed; transform:none; }

/* 模态放大 */
#modal { display:none; position:fixed; inset:0; background:rgba(0,0,0,.75);
         z-index:1000; align-items:center; justify-content:center; cursor:zoom-out; }
#modal.show { display:flex; }
#modal img { max-width:90vw; max-height:90vh; border-radius:12px;
             box-shadow:0 8px 40px rgba(0,0,0,.5); }

/* 欢迎语 */
.welcome { text-align:center; color:#aaa; font-size:13px; margin:auto; padding:40px; }
.welcome .icon { font-size:40px; margin-bottom:12px; }
.welcome h2 { color:#555; font-size:16px; margin-bottom:8px; }
</style>
</head>
<body>

<div class="topbar">
  <div>
    <div class="h1" style="font-size:17px;font-weight:700">📊 财报智能问数助手</div>
    <div class="subtitle">金花股份(600080) · 华润三九(000999) · 2022-2025</div>
  </div>
  <button class="reset-btn" onclick="resetChat()">🔄 清空对话</button>
</div>

<div class="main">
  <!-- 侧边栏 -->
  <div class="sidebar">
    <h3>💡 快捷提问</h3>
    <div class="quick-item" onclick="ask('华润三九2024年的营业收入和净利润分别是多少？')">华润三九2024年收入和利润</div>
    <div class="quick-item" onclick="ask('对比两家公司2024FY的毛利率和净利率')">两家公司盈利能力对比</div>
    <div class="quick-item" onclick="ask('金花股份近几年营收趋势如何？用折线图展示')">金花股份营收趋势</div>
    <div class="quick-item" onclick="ask('华润三九2022年至今每期的研发费用变化')">华润三九研发投入趋势</div>
    <div class="quick-item" onclick="ask('哪家公司的资产负债率更高？')">资产负债率对比</div>
    <div class="quick-item" onclick="ask('金花股份各期现金流状况如何？')">金花股份现金流</div>
    <div class="quick-item" onclick="ask('华润三九2025Q3的每股收益是多少？')">华润三九最新每股收益</div>
    <div class="quick-item" onclick="ask('两家公司的股东权益合计对比')">股东权益对比</div>
  </div>

  <!-- 聊天 -->
  <div class="chat-wrap">
    <div class="chat-box" id="chatBox">
      <div class="welcome">
        <div class="icon">🤖</div>
        <h2>你好！我是财报智能分析助手</h2>
        <p>你可以问我关于金花股份和华润三九财务数据的任何问题<br>
           支持自动生成SQL、图表可视化和专业分析</p>
      </div>
    </div>
    <div class="input-area">
      <div class="input-wrap">
        <textarea id="inputBox" rows="1" placeholder="输入财务问题，如：华润三九2024年净利润是多少？"
                  onkeydown="handleKey(event)" oninput="autoResize(this)"></textarea>
        <button class="send-btn" id="sendBtn" onclick="sendMsg()">➤</button>
      </div>
    </div>
  </div>
</div>

<!-- 图片放大模态 -->
<div id="modal" onclick="closeModal()">
  <img id="modalImg" src="" alt="">
</div>

<script>
const sessionId = 'sess_' + Math.random().toString(36).slice(2);
let sending = false;
const chatBox = document.getElementById('chatBox');

function autoResize(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 120) + 'px';
}

function handleKey(e) {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(); }
}

function ask(q) {
  document.getElementById('inputBox').value = q;
  sendMsg();
}

function appendMsg(role, content) {
  // 移除欢迎语
  const welcome = chatBox.querySelector('.welcome');
  if (welcome) welcome.remove();

  const div = document.createElement('div');
  div.className = `msg ${role}`;
  div.innerHTML = `
    <div class="avatar ${role === 'user' ? 'user' : 'bot'}">${role === 'user' ? '我' : 'AI'}</div>
    <div class="bubble ${role === 'user' ? 'user' : 'bot'}">${content}</div>`;
  chatBox.appendChild(div);
  chatBox.scrollTop = chatBox.scrollHeight;
  return div;
}

function appendBot(data) {
  const welcome = chatBox.querySelector('.welcome');
  if (welcome) welcome.remove();

  let html = `<div style="white-space:pre-wrap">${escHtml(data.answer)}</div>`;

  // SQL
  if (data.sql) {
    html += `<div class="sql-toggle" onclick="toggleSql(this)">▶ 查看SQL</div>
             <div class="sql-block">${escHtml(data.sql)}</div>`;
  }

  // 表格
  if (data.table && data.columns) {
    html += buildTable(data.columns, data.table);
  }

  // 图表
  if (data.chart_b64) {
    html += `<img class="chart-img" src="data:image/png;base64,${data.chart_b64}"
             onclick="openModal(this)" alt="图表">`;
  }

  const div = document.createElement('div');
  div.className = 'msg bot';
  div.innerHTML = `
    <div class="avatar bot">AI</div>
    <div class="bubble bot">${html}</div>`;
  chatBox.appendChild(div);
  chatBox.scrollTop = chatBox.scrollHeight;
}

function buildTable(cols, rows) {
  let h = '<table class="result-table"><thead><tr>';
  cols.forEach(c => h += `<th>${escHtml(c)}</th>`);
  h += '</tr></thead><tbody>';
  rows.slice(0, 30).forEach(row => {
    h += '<tr>';
    cols.forEach(c => {
      let v = row[c];
      if (typeof v === 'number') v = v.toLocaleString('zh-CN', {maximumFractionDigits: 2});
      h += `<td>${v ?? ''}</td>`;
    });
    h += '</tr>';
  });
  h += '</tbody></table>';
  if (rows.length > 30) h += `<div style="font-size:12px;color:#999;margin-top:4px">仅显示前30行</div>`;
  return h;
}

function toggleSql(el) {
  const block = el.nextElementSibling;
  const show = block.style.display !== 'block';
  block.style.display = show ? 'block' : 'none';
  el.textContent = (show ? '▼ ' : '▶ ') + '查看SQL';
}

function escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function openModal(img) {
  document.getElementById('modalImg').src = img.src;
  document.getElementById('modal').classList.add('show');
}
function closeModal() {
  document.getElementById('modal').classList.remove('show');
}

async function sendMsg() {
  if (sending) return;
  const input = document.getElementById('inputBox');
  const q = input.value.trim();
  if (!q) return;

  input.value = '';
  input.style.height = 'auto';
  appendMsg('user', escHtml(q));

  // 加载动画
  const loading = document.createElement('div');
  loading.className = 'msg bot';
  loading.innerHTML = `<div class="avatar bot">AI</div>
    <div class="bubble bot"><div class="typing">
      <div class="dot"></div><div class="dot"></div><div class="dot"></div>
    </div></div>`;
  chatBox.appendChild(loading);
  chatBox.scrollTop = chatBox.scrollHeight;

  sending = true;
  document.getElementById('sendBtn').disabled = true;

  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({question: q, session_id: sessionId})
    });
    const data = await res.json();
    loading.remove();
    appendBot(data);
  } catch(e) {
    loading.remove();
    appendMsg('bot', '网络错误：' + e.message);
  } finally {
    sending = false;
    document.getElementById('sendBtn').disabled = false;
    input.focus();
  }
}

async function resetChat() {
  await fetch('/api/reset', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({session_id: sessionId})
  });
  chatBox.innerHTML = `<div class="welcome">
    <div class="icon">🤖</div>
    <h2>对话已清空</h2>
    <p>重新开始你的财报查询之旅</p>
  </div>`;
}
</script>
</body>
</html>
"""

if __name__ == '__main__':
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8080"))
    print("=" * 50)
    print("  财报智能问数助手")
    print(f"  监听：http://{host}:{port}")
    print("=" * 50)
    app.run(debug=False, host=host, port=port)
