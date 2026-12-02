import html
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime

from openai import OpenAI

import config

PRIORITY_SOURCES = [
    "ICASA / 监管政策",
    "Vodacom News",
    "MTN Group News",
    "Telkom / Cell C / Rain",
]


def select_balanced_sample(news_items, limit):
    """按源均衡轮询抽样（优先保障核心运营商/监管源，杜绝单一综合媒体霸屏）"""
    by_source = defaultdict(list)
    for item in news_items:
        by_source[item.get("source", "Other")].append(item)

    for src in by_source:
        by_source[src].sort(
            key=lambda x: (
                x.get("relevance_score", 0),
                bool(x.get("full_content")),
                x.get("pub_date", ""),
            ),
            reverse=True,
        )

    ordered_sources = [s for s in PRIORITY_SOURCES if s in by_source]
    ordered_sources += [s for s in by_source if s not in ordered_sources]

    selected = []
    while len(selected) < limit and any(by_source[s] for s in ordered_sources):
        for src in ordered_sources:
            if by_source[src]:
                selected.append(by_source[src].pop(0))
                if len(selected) >= limit:
                    break
    return selected


def extract_json_payload(raw_text):
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


def resolve_verified_url(item, id_to_url, valid_urls):
    """严格基于输入编号反查真实 URL，彻底消灭大模型幻觉链接"""
    src_id = item.get("source_id")
    if isinstance(src_id, int) and src_id in id_to_url:
        return id_to_url[src_id]
    if isinstance(src_id, str) and src_id.isdigit() and int(src_id) in id_to_url:
        return id_to_url[int(src_id)]
    candidate = str(item.get("url", "")).strip()
    if candidate in valid_urls:
        return candidate
    return ""


def render_link_html(url, bold=True):
    if not url:
        return ""
    safe_url = html.escape(url, quote=True)
    weight = "font-weight:600;" if bold else ""
    return (
        f' <a href="{safe_url}" style="color:#2563eb;font-size:13px;'
        f'{weight}text-decoration:none;">[原文]</a>'
    )


def render_report_html(report_data, mode_cn, focus_str, id_to_url):
    valid_urls = set(id_to_url.values())

    pulse = html.escape(str(report_data.get("market_pulse", "")).strip())
    t0_list = report_data.get("t0") or []
    t1_list = report_data.get("t1") or []
    t2_list = report_data.get("t2") or []

    # ② 核心事件解读 T0
    t0_cards = []
    for item in t0_list:
        title = html.escape(str(item.get("title", "")).strip())
        summary = html.escape(str(item.get("summary", "")).strip())
        analysis = html.escape(str(item.get("analysis", "")).strip())
        if not title and not summary:
            continue
        link_tag = render_link_html(resolve_verified_url(item, id_to_url, valid_urls), bold=True)
        t0_cards.append(f"""
  <div style="border:1px solid #fecaca;border-radius:8px;padding:18px 20px;margin-bottom:14px;background:#fff;">
    <div style="display:inline-block;background:#dc2626;color:#fff;font-size:11px;font-weight:700;padding:2px 8px;border-radius:3px;margin-bottom:10px;letter-spacing:0.5px;">T0 · 核心事件</div>
    <h3 style="margin:0 0 10px 0;font-family:'Segoe UI',sans-serif;font-size:17px;color:#1e293b;line-height:1.4;">
      {title}{link_tag}
    </h3>
    <p style="font-family:'Segoe UI',sans-serif;font-size:14px;color:#475569;line-height:1.65;margin:0 0 12px 0;">
      <strong>📋 事件：</strong>{summary}
    </p>
    <div style="background:#eff6ff;border-left:3px solid #3b82f6;padding:10px 14px;border-radius:4px;font-family:'Segoe UI',sans-serif;font-size:14px;color:#1d4ed8;line-height:1.6;">
      💡 <strong>📊 分析建议：</strong>{analysis}
    </div>
  </div>""")

    t0_section = ""
    if t0_cards:
        t0_section = f"""
<div style="margin-bottom:30px;">
  <h2 style="font-family:'Segoe UI',sans-serif;font-size:17px;font-weight:700;color:#0f172a;border-bottom:2px solid #e2e8f0;padding-bottom:8px;margin-bottom:16px;">
    🔥 核心事件解读
  </h2>
  {''.join(t0_cards)}
</div>"""
    else:
        t0_section = """
<div style="margin-bottom:30px;">
  <h2 style="font-family:'Segoe UI',sans-serif;font-size:17px;font-weight:700;color:#0f172a;border-bottom:2px solid #e2e8f0;padding-bottom:8px;margin-bottom:16px;">
    🔥 核心事件解读
  </h2>
  <p style="font-size:14px;color:#64748b;margin:0;">本期暂无达到 T0 级别的重大电信战略或监管事件。</p>
</div>"""

    # ③ 关键动态 T1
    t1_items = []
    for item in t1_list:
        summary = html.escape(str(item.get("summary", "")).strip())
        if not summary:
            continue
        link_tag = render_link_html(resolve_verified_url(item, id_to_url, valid_urls), bold=True)
        t1_items.append(f'    <li style="margin-bottom:10px;">{summary}{link_tag}</li>')

    t1_section = ""
    if t1_items:
        t1_section = f"""
<div style="margin-bottom:28px;">
  <h2 style="font-family:'Segoe UI',sans-serif;font-size:17px;font-weight:700;color:#0f172a;border-bottom:2px solid #e2e8f0;padding-bottom:8px;margin-bottom:14px;">
    ⚡ 关键动态
  </h2>
  <ul style="margin:0;padding-left:18px;font-family:'Segoe UI',sans-serif;font-size:14px;color:#334155;line-height:1.7;">
{chr(10).join(t1_items)}
  </ul>
</div>"""

    # ④ 科技速览 T2
    t2_items = []
    for item in t2_list:
        summary = html.escape(str(item.get("summary", "")).strip())
        if not summary:
            continue
        link_tag = render_link_html(resolve_verified_url(item, id_to_url, valid_urls), bold=False)
        t2_items.append(f'    <li style="margin-bottom:8px;">{summary}{link_tag}</li>')

    t2_section = ""
    if t2_items:
        t2_section = f"""
<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:16px 18px;margin-bottom:10px;">
  <h2 style="margin:0 0 12px 0;font-family:'Segoe UI',sans-serif;font-size:15px;font-weight:700;color:#64748b;">
    🌐 科技速览 <span style="font-size:12px;font-weight:400;">（与SA电信相关）</span>
  </h2>
  <ul style="margin:0;padding-left:18px;font-family:'Segoe UI',sans-serif;font-size:14px;color:#64748b;line-height:1.7;">
{chr(10).join(t2_items)}
  </ul>
</div>"""

    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="margin:0;padding:0;background:#fff;font-family:'Segoe UI',Helvetica,Arial,sans-serif;color:#334155;">
  <div style="max-width:660px;margin:0 auto;padding:40px 20px;">

    <!-- 报告头部 -->
    <div style="text-align:center;border-bottom:1px solid #e2e8f0;padding-bottom:24px;margin-bottom:28px;">
      <div style="display:inline-block;background:#0ea5e9;color:#fff;font-size:11px;font-weight:700;padding:3px 10px;border-radius:12px;letter-spacing:1px;margin-bottom:10px;">
        SOUTH AFRICA · TELECOM INTELLIGENCE
      </div>
      <h1 style="margin:0;color:#0f172a;font-size:24px;font-weight:800;letter-spacing:-0.5px;">
        🇿🇦 南非电信行业{mode_cn}
      </h1>
      <p style="margin:8px 0 0 0;color:#94a3b8;font-size:12px;letter-spacing:0.5px;">
        {datetime.now().strftime('%Y年%m月%d日')} &nbsp;|&nbsp; Powered by AI Agent
      </p>
    </div>

    <!-- ① AI Market Pulse -->
    <div style="background:#f0f9ff;border-left:4px solid #0ea5e9;padding:16px 20px;margin-bottom:28px;border-radius:4px;">
      <h3 style="margin:0 0 10px 0;color:#0c4a6e;font-family:'Segoe UI',sans-serif;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.8px;">
        🤖 AI Market Pulse · {focus_str}南非电信市场
      </h3>
      <p style="font-family:'Segoe UI',sans-serif;font-size:15px;color:#1e3a5f;line-height:1.75;margin:0;">
        {pulse}
      </p>
    </div>
    {t0_section}
    {t1_section}
    {t2_section}

    <div style="border-top:1px solid #f1f5f9;padding-top:16px;text-align:center;color:#cbd5e1;font-size:11px;margin-top:20px;">
      本报告由 AI 自动生成，仅供内部参考，不构成投资建议
    </div>
  </div>
</body>
</html>"""


def analyze():
    if not config.LLM_API_KEY:
        print("❌ 错误：未配置 LLM_API_KEY 环境变量")
        sys.exit(1)

    # ================= 1. 读取数据 =================
    try:
        with open(config.RAW_NEWS_FILE, "r", encoding="utf-8") as f:
            news_items = json.load(f)
    except FileNotFoundError:
        print("❌ 错误：找不到数据文件，请先运行 1_scrape.py")
        sys.exit(1)
    except Exception as e:
        print(f"❌ 读取数据出错: {e}")
        sys.exit(1)

    if not news_items:
        print("❌ 错误：抓取数据为空")
        sys.exit(1)

    # ================= 2. 按源均衡抽样并构造 Input Text =================
    limit = config.AI_SAMPLE_LIMIT
    sample = select_balanced_sample(news_items, limit)
    full_count = sum(1 for x in sample if x.get("full_content"))
    src_dist = defaultdict(int)
    for x in sample:
        src_dist[x.get("source", "Other")] += 1

    print(f"待分析: {len(news_items)} 条 -> 均衡送入 AI: {len(sample)} 条（含全文: {full_count} 篇）")
    print(f"数据源分布: {dict(src_dist)}")

    id_to_url = {}
    formatted_lines = []
    for idx, x in enumerate(sample, start=1):
        id_to_url[idx] = x.get("link", "")
        full_content = (x.get("full_content") or "").strip()
        description = (x.get("description") or "").strip()
        pub_date = (x.get("pub_date") or "").strip()

        if full_content:
            body_text = full_content[:1200]
            body_label = "全文摘录"
        elif description:
            body_text = description.replace("\n", " ")[:300]
            body_label = "RSS摘要"
        else:
            body_text = "（无正文，仅参考标题，严禁脑补未提及细节）"
            body_label = "无"

        date_tag = f" | {pub_date}" if pub_date else ""
        formatted_lines.append(
            f"[ID: {idx}] [{x.get('source', '')}{date_tag}] {x.get('title', '')}\n"
            f"  {body_label}: {body_text}"
        )

    input_text = "\n\n".join(formatted_lines)

    # ================= 3. 构造 Prompt（严格 JSON 输出） =================
    mode_meta = {
        "DAILY":   ("日报", "今日", "3句", "2-4条", "5-8条", "≤3条"),
        "WEEKLY":  ("周报", "过去一周", "5句", "4-6条", "8-12条", "≤5条"),
        "MONTHLY": ("月度深度报告", "上个月", "5-8句", "6-10条", "10-15条", "≤8条"),
    }
    mode_cn, focus_str, pulse_len, t0_quota, t1_quota, t2_quota = mode_meta.get(
        config.REPORT_MODE, mode_meta["DAILY"]
    )

    prompt = f"""
# Role & Mission
你是一位深耕南非电信市场 15 年的行业战略分析师，服务对象是电信公司高管团队。
请从下方新闻中精准提炼南非电信行业情报，输出用于生成《南非电信行业{mode_cn}》的严格 JSON 数据。

# 内容纪律（必须严格遵守）
1. 【必须排除】体育、娱乐、汽车、生活方式、纯消费电子评测，以及重复新闻（同一事件只选信息最完整、有全文的 1 条）。
2. 【核心关注范围】
   - 运营商动态：Vodacom、MTN South Africa、Telkom（含 Openserve）、Rain、Cell C（资费、套餐、财报/ARPU、网络质量）
   - 网络基础设施：5G/4G、频谱、光纤 FNO（Vumatel、Openserve、Frogfoot、MetroFibre、DFA）、家宽竞争、FWA、Starlink 南非进展
   - 监管与政策：ICASA、DCDT、Competition Commission 决定、频谱/互联互通/漫游/并购审批（如 Maziv）
   - 市场竞争与商业：运营商并购、基站共享、MVNO、运营商企业 ICT/云服务大单
3. 【宁缺毋滥与事实约束】
   - 所有事实与数字必须严格来自输入正文/摘要，严禁仅凭标题臆测。
   - 若本期真正符合标准的电信新闻较少，允许少于目标条数甚至让对应数组为空 `[]`，严禁拿非电信新闻凑数。
   - 每条新闻必须准确填写对应输入条目的整数 `source_id`。

# 分级标准与本期目标条数（{mode_cn}）
- `market_pulse`（{pulse_len}）：{focus_str}南非电信市场总结与战略洞察，须点名具体运营商。
- `t0`（目标 {t0_quota}）：核心事件——主要运营商重大战略/财务/网络决策、ICASA/政府重磅政策、改变竞争态势的重大资费变化。
- `t1`（目标 {t1_quota}）：关键动态——T0 周边补充、中小运营商/区域光纤部署、早期监管动向。
- `t2`（目标 {t2_quota}）：科技速览——与南非电信直接相关的 AI 网络优化、数据中心、海缆或供应链动态。

# Input Data
<input_data>
{input_text}
</input_data>

# Output Format
仅返回一个合法的 JSON 对象（不要输出任何解释或 Markdown 标记），字段结构必须严格如下：
{{
  "market_pulse": "字符串，{pulse_len}",
  "t0": [
    {{
      "source_id": 1,
      "title": "精炼中文标题",
      "summary": "事件概述（≤120字，严格基于正文事实）",
      "analysis": "对南非电信竞争格局的影响 + 针对具体运营商的可操作建议（≤120字）"
    }}
  ],
  "t1": [
    {{
      "source_id": 5,
      "summary": "一句话中文摘要（含关键数字/事实）"
    }}
  ],
  "t2": [
    {{
      "source_id": 12,
      "summary": "一句话中文摘要（需体现与SA电信的关联）"
    }}
  ]
}}
"""

    # ================= 4. 调用 AI（含重试与 JSON 校验） =================
    max_tok = 6000 if config.REPORT_MODE == "DAILY" else 8192
    print(f"调用 AI 分析（model={config.LLM_MODEL}, mode={config.REPORT_MODE}, max_tokens={max_tok}）...")

    client = OpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL)
    report_data = None
    use_json_mode = True

    for attempt in range(3):
        try:
            kwargs = {
                "model": config.LLM_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.25,
                "max_tokens": max_tok,
            }
            if use_json_mode:
                kwargs["response_format"] = {"type": "json_object"}

            resp = client.chat.completions.create(**kwargs)
            raw_content = resp.choices[0].message.content or ""
            report_data = extract_json_payload(raw_content)
            print(
                f"✅ AI 分析完成 | T0: {len(report_data.get('t0') or [])} 条 | "
                f"T1: {len(report_data.get('t1') or [])} 条 | "
                f"T2: {len(report_data.get('t2') or [])} 条"
            )
            break
        except Exception as e:
            err_msg = str(e)
            print(f"⚠️ 第 {attempt + 1}/3 次失败: {err_msg}")
            if "response_format" in err_msg.lower():
                use_json_mode = False
            if attempt < 2:
                time.sleep((attempt + 1) * 5)
            else:
                print("❌ 三次重试均失败，中止管道")
                sys.exit(1)

    # ================= 5. Python 渲染安全 HTML =================
    final_html = render_report_html(report_data, mode_cn, focus_str, id_to_url)
    with open(config.REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(final_html)
    print(f"📄 报告已保存至 {config.REPORT_FILE}，大小: {len(final_html):,} 字符")


if __name__ == "__main__":
    analyze()
