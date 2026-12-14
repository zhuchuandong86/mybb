import email.utils
import json
import os
import re
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

import requests
import trafilatura
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import config

try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

try:
    from googlenewsdecoder import new_decoderv1
    HAS_GNEWS_DECODER = True
except ImportError:
    HAS_GNEWS_DECODER = False


# =====================================================================
# 数据源配置
# =====================================================================
SOURCES = [
    {
        "name": "TechCentral",
        "rss": "https://techcentral.co.za/feed/",
        "google_query": "site:techcentral.co.za",
    },
    {
        "name": "MyBroadband",
        "rss": "https://mybroadband.co.za/news/feed/",
        "google_query": "site:mybroadband.co.za",
    },
    {
        "name": "ITWeb",
        "rss": "https://www.itweb.co.za/rss",
        "google_query": "site:itweb.co.za",
    },
    {
        "name": "IT News Africa",
        "rss": "https://www.itnewsafrica.com/feed/",
        "google_query": 'site:itnewsafrica.com ("South Africa" OR telecom OR Vodacom OR MTN OR Telkom)',
    },
    {
        "name": "Connecting Africa",
        "rss": None,
        "google_query": 'site:connectingafrica.com ("South Africa" OR Vodacom OR MTN OR Telkom OR Rain OR Cell C)',
    },
    {
        "name": "Vodacom News",
        "rss": None,
        "google_query": 'Vodacom ("South Africa" OR spectrum OR 5G OR fibre OR Maziv OR earnings OR tariff) -site:mybroadband.co.za -site:techcentral.co.za',
    },
    {
        "name": "MTN Group News",
        "rss": None,
        "google_query": 'MTN ("South Africa" OR telecom OR 5G OR fintech OR MoMo OR results OR spectrum) -site:mybroadband.co.za -site:techcentral.co.za',
    },
    {
        "name": "Telkom / Cell C / Rain",
        "rss": None,
        "google_query": '(Telkom OR Openserve OR "Cell C" OR "Rain 5G" OR Vumatel) (telecom OR fibre OR 5G OR network OR results) -site:mybroadband.co.za -site:techcentral.co.za',
    },
    {
        "name": "ICASA / 监管政策",
        "rss": None,
        "google_query": '(ICASA OR DCDT OR "Competition Commission") (telecom OR spectrum OR Starlink OR Vodacom OR MTN OR Maziv OR fibre OR license)',
    },
]

PRIORITY_SOURCES = [
    "ICASA / 监管政策",
    "Vodacom News",
    "MTN Group News",
    "Telkom / Cell C / Rain",
]
PRIORITY_SOURCES_SET = set(PRIORITY_SOURCES)

# =====================================================================
# 电信相关性打分词库
# =====================================================================
HIGH_VALUE_KW = [
    r"\bvodacom\b", r"\bmtn\b", r"\btelkom\b", r"\bopenserve\b", r"\bcell c\b",
    r"\brain\b", r"\bicasa\b", r"\bdcdt\b", r"\bmaziv\b", r"\bvumatel\b",
    r"\bfrogfoot\b", r"\bmetrofibre\b", r"\bstarlink\b", r"\bspectrum\b",
    r"\b5g\b", r"\bfwa\b", r"\bmvno\b", r"\bfibre\b", r"\bfiber\b", r"\barpu\b",
    r"\btelecom", r"\bmobile network\b", r"\bcompetition commission\b",
    r"\bairtime\b", r"\bprepaid\b", r"\bpostpaid\b", r"\bcellular\b",
]
MEDIUM_KW = [
    r"\b4g\b", r"\blte\b", r"\bdata price", r"\bbroadband\b", r"\bwisp\b",
    r"\broaming\b", r"\bbase station\b", r"\btower\b", r"\bisp\b", r"\bliquid\b",
    r"\bseacom\b", r"\bsubsea\b", r"\bdata cent", r"\bict\b", r"\bcapex\b",
    r"\bcloud\b", r"\bdark fibre\b", r"\bdfa\b", r"\bherotel\b", r"\bsatel",
]
NEGATIVE_KW = [
    r"\bdstv\b", r"\bmultichoice\b", r"\btoyota\b", r"\bchery\b", r"\bsuv\b",
    r"\bvehicle\b", r"\bsmartwatch\b", r"\bgaming\b", r"\bnetflix\b",
    r"\bfuel price\b", r"\bpetrol\b", r"\bwhatsapp scam\b", r"\bblack friday\b",
    r"\bload-shedding schedule\b", r"\bweather\b", r"\bfootball\b", r"\brugby\b",
]

JUNK_PATTERNS = (
    "just a moment",
    "enable javascript",
    "access denied",
    "subscribe to read",
    "subscribe to continue",
    "403 forbidden",
    "are you a robot",
    "verify you are human",
    "attention required",
    "cloudflare",
    "please turn javascript on",
)

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source", "oc",
}


# =====================================================================
# 基础工具：HTTP Session、清洗、去重、相关性打分、正文质量门禁
# =====================================================================
def make_requests_session():
    session = requests.Session()
    adapter = HTTPAdapter(
        pool_connections=20,
        pool_maxsize=40,
        max_retries=Retry(
            total=2,
            backoff_factor=0.6,
            status_forcelist=[429, 500, 502, 503, 504],
        ),
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-ZA,en-US;q=0.9,en;q=0.8",
    })
    return session


def make_rss_session():
    """RSS 抓取也优先使用 curl_cffi，绕过 MyBroadband / IT News Africa 的 Cloudflare 403"""
    if HAS_CURL_CFFI:
        return cffi_requests.Session(impersonate="chrome")
    return make_requests_session()


def clean_html_text(raw_html):
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "iframe", "noscript"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())
    text = re.sub(r"The post .*? appeared first on .*?\.?$", "", text, flags=re.IGNORECASE).strip()
    return text


def normalize_url(url):
    if not url:
        return ""
    try:
        parsed = urlparse(url.strip())
        query_items = [
            (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in TRACKING_PARAMS
        ]
        clean_path = parsed.path.rstrip("/")
        return urlunparse((
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            "",
            urlencode(sorted(query_items)),
            "",
        ))
    except Exception:
        return url.strip()


def normalize_title(title):
    if not title:
        return ""
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def is_duplicate_title(norm_title, seen_titles, threshold=0.86):
    if not norm_title:
        return False
    if norm_title in seen_titles:
        return True
    for existing in seen_titles:
        if abs(len(norm_title) - len(existing)) > max(len(norm_title), len(existing)) * 0.3:
            continue
        if SequenceMatcher(None, norm_title, existing).ratio() >= threshold:
            return True
    return False


def calc_relevance_score(article):
    text = f"{article.get('title', '')} {article.get('description', '')}".lower()
    score = 3 if article.get("source") in PRIORITY_SOURCES_SET else 0
    score += sum(3 for kw in HIGH_VALUE_KW if re.search(kw, text))
    score += sum(1 for kw in MEDIUM_KW if re.search(kw, text))
    score -= sum(2 for kw in NEGATIVE_KW if re.search(kw, text))
    return score


def is_valid_content(text, min_chars=None):
    min_len = min_chars if min_chars is not None else config.MIN_VALID_CONTENT_CHARS
    if not text or len(text.strip()) < min_len:
        return False
    head = text[:500].lower()
    return not any(p in head for p in JUNK_PATTERNS)


def parse_pub_date(pub_str):
    if not pub_str:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt
    except Exception:
        return None


def select_balanced_candidates(articles, limit):
    """抓全文/解码前按源均衡轮询挑选，避免单一媒体占满名额"""
    by_source = defaultdict(list)
    for a in articles:
        by_source[a.get("source", "Other")].append(a)

    for src in by_source:
        by_source[src].sort(
            key=lambda x: (
                x.get("relevance_score", 0),
                bool(x.get("full_content")),
                x.get("pub_date", ""),
            ),
            reverse=True,
        )

    ordered = [s for s in PRIORITY_SOURCES if s in by_source]
    ordered += [s for s in by_source if s not in ordered]

    picked = []
    while len(picked) < limit and any(by_source[s] for s in ordered):
        for src in ordered:
            if by_source[src]:
                picked.append(by_source[src].pop(0))
                if len(picked) >= limit:
                    break
    return picked


# =====================================================================
# 历史归档管理（跨天去重 + 周/月报本地聚合 + 防脏数据污染）
# =====================================================================
def get_history_files_in_window(days, include_today=False, today_str=None):
    if today_str is None:
        today_str = datetime.now().strftime("%Y-%m-%d")
    today_dt = datetime.strptime(today_str, "%Y-%m-%d").date()
    start_dt = today_dt - timedelta(days=days)

    matched = []
    if not os.path.isdir(config.HISTORY_DIR):
        return matched

    for fname in sorted(os.listdir(config.HISTORY_DIR)):
        if not fname.endswith(".json"):
            continue
        date_part = fname[:-5]
        try:
            file_dt = datetime.strptime(date_part, "%Y-%m-%d").date()
        except ValueError:
            continue
        if include_today:
            if start_dt <= file_dt <= today_dt:
                matched.append(os.path.join(config.HISTORY_DIR, fname))
        else:
            if start_dt <= file_dt < today_dt:
                matched.append(os.path.join(config.HISTORY_DIR, fname))
    return matched


def load_history_seen(days, today_str):
    seen_urls, seen_titles = set(), set()
    files = get_history_files_in_window(days=days, include_today=False, today_str=today_str)
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                items = json.load(f)
            if not isinstance(items, list):
                continue
            for a in items:
                u = normalize_url(a.get("link", ""))
                t = normalize_title(a.get("title", ""))
                if u and "news.google.com" not in u:
                    seen_urls.add(u)
                if t:
                    seen_titles.add(t)
        except Exception:
            continue
    return seen_urls, seen_titles, len(files)


def save_today_history(articles, today_str):
    """仅保存有效记录，自动清理同日遗留的未解码 Google 脏链接"""
    valid_new = [a for a in articles if "news.google.com" not in a.get("link", "")]
    full_ok = sum(1 for a in valid_new if a.get("full_content"))
    if not valid_new or full_ok == 0:
        print("⚠️ 本次未抓到有效正文，跳过写入 history 以防污染历史归档。")
        return articles

    path = os.path.join(config.HISTORY_DIR, f"{today_str}.json")
    existing = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    # 自动剔除旧的坏 Google 链接
                    existing = [
                        x for x in loaded
                        if "news.google.com" not in x.get("link", "")
                    ]
        except Exception:
            existing = []

    merged = []
    seen_urls = set()
    for a in valid_new + existing:
        nu = normalize_url(a.get("link", ""))
        if nu and nu in seen_urls:
            continue
        if nu:
            seen_urls.add(nu)
        merged.append(a)

    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    print(f"💾 已归档今日有效数据至 {os.path.relpath(path, config.BASE_DIR)}（共 {len(merged)} 条，含全文 {full_ok} 篇）")
    return merged


def load_history_articles(days, today_str):
    files = get_history_files_in_window(days=days, include_today=True, today_str=today_str)
    all_items = []
    seen_urls, seen_titles = set(), set()

    for path in reversed(files):
        try:
            with open(path, "r", encoding="utf-8") as f:
                items = json.load(f)
            if not isinstance(items, list):
                continue
            for a in items:
                nu = normalize_url(a.get("link", ""))
                nt = normalize_title(a.get("title", ""))
                if (nu and nu in seen_urls) or is_duplicate_title(nt, seen_titles):
                    continue
                if nu:
                    seen_urls.add(nu)
                if nt:
                    seen_titles.add(nt)
                if "relevance_score" not in a:
                    a["relevance_score"] = calc_relevance_score(a)
                all_items.append(a)
        except Exception:
            continue

    all_items.sort(
        key=lambda x: (
            bool(x.get("full_content")),
            x.get("relevance_score", 0),
            x.get("pub_date", ""),
        ),
        reverse=True,
    )
    return all_items, len(files)


# =====================================================================
# RSS 抓取（Direct RSS 支持 curl_cffi + Atom；Google RSS 增加本地时间截断）
# =====================================================================
def scrape_direct_rss(session, source_name, rss_url, lookback_hours=36):
    articles = []
    print(f"--- [Direct RSS] 抓取 {source_name} (过去 {lookback_hours}h) ---")
    cutoff = datetime.now().astimezone() - timedelta(hours=lookback_hours)

    try:
        resp = session.get(
            rss_url,
            headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"},
            timeout=15,
        )
        if resp.status_code != 200:
            print(f"❌ {source_name} (Direct): HTTP {resp.status_code}")
            return None

        soup = BeautifulSoup(resp.content, "xml")
        items = soup.find_all("item") or soup.find_all("entry")
        prefilled_count = 0

        for item in items:
            pub_tag = item.find("pubDate") or item.find("published") or item.find("updated")
            pub_str = pub_tag.get_text(strip=True) if pub_tag else None
            art_dt = parse_pub_date(pub_str)
            if art_dt and art_dt < cutoff:
                continue

            title = item.title.get_text(strip=True) if item.title else ""
            link_tag = item.find("link")
            link = ""
            if link_tag:
                link = link_tag.get_text(strip=True) or link_tag.get("href", "").strip()
            if not title or not link:
                continue

            desc_tag = item.find("description") or item.find("summary")
            desc_clean = clean_html_text(desc_tag.get_text())[:500] if desc_tag else ""

            content_tag = item.find("content:encoded") or item.find("encoded") or item.find("content")
            rss_body = clean_html_text(content_tag.get_text()) if content_tag else ""

            full_content = ""
            fetch_method = ""
            if len(rss_body) >= 400 and is_valid_content(rss_body):
                full_content = rss_body[: config.MAX_CONTENT_CHARS]
                fetch_method = "rss_fulltext"
                prefilled_count += 1

            articles.append({
                "source": source_name,
                "title": title,
                "link": link,
                "pub_date": art_dt.strftime("%Y-%m-%d %H:%M") if art_dt else "",
                "description": desc_clean,
                "full_content": full_content,
                "fetch_method": fetch_method,
            })

        print(
            f"✅ {source_name} (Direct): {len(articles)}/{len(items)} 条 "
            f"(RSS 直出全文: {prefilled_count} 篇)"
        )
        return articles
    except Exception as e:
        print(f"❌ {source_name} (Direct) Error: {e}")
        return None


def scrape_google_rss(session, source_name, query, days="2d", lookback_hours=48):
    articles = []
    print(f"--- [Google RSS] 抓取 {source_name} (过去 {days} / 硬截断 {lookback_hours}h) ---")
    encoded_q = quote_plus(f"{query} when:{days}")
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-ZA&gl=ZA&ceid=ZA:en"
    cutoff = datetime.now().astimezone() - timedelta(hours=lookback_hours)

    try:
        resp = session.get(
            url,
            headers={"Accept": "application/rss+xml, application/xml, text/xml, */*"},
            timeout=20,
        )
        if resp.status_code != 200:
            print(f"❌ {source_name} (Google): HTTP {resp.status_code}")
            return articles

        soup = BeautifulSoup(resp.content, "xml")
        items = soup.find_all("item")
        dropped_old = 0

        for item in items:
            pub_str = item.pubDate.get_text(strip=True) if item.pubDate else None
            art_dt = parse_pub_date(pub_str)
            # 关键修复：Google RSS 的 when:Xd 在复杂查询下常混入数月前旧闻，必须本地硬截断
            if art_dt and art_dt < cutoff:
                dropped_old += 1
                continue

            raw_title = item.title.get_text(strip=True) if item.title else ""
            title = raw_title.rsplit(" - ", 1)[0].strip() if " - " in raw_title else raw_title
            link = item.link.get_text(strip=True) if item.link else ""
            if not title or not link:
                continue

            desc_raw = item.description.get_text() if item.description else ""
            desc_clean = clean_html_text(desc_raw)[:300]

            articles.append({
                "source": source_name,
                "title": title,
                "link": link,
                "pub_date": art_dt.strftime("%Y-%m-%d %H:%M") if art_dt else "",
                "description": desc_clean,
                "full_content": "",
                "fetch_method": "",
            })

        print(f"✅ {source_name} (Google): 有效 {len(articles)}/{len(items)} 条 (剔除超期旧闻: {dropped_old} 条)")
    except Exception as e:
        print(f"❌ {source_name} (Google) Error: {e}")

    return articles


# =====================================================================
# Google News 真实 URL 解码（仅针对精选后的候选，防止 429 限流）
# =====================================================================
def decode_google_urls(articles):
    google_items = [a for a in articles if "news.google.com" in a.get("link", "")]
    if not google_items:
        return 0, 0

    if not HAS_GNEWS_DECODER:
        print("❌ 严重警告：未安装 googlenewsdecoder，请检查 requirements.txt 是否已提交！")
        return 0, len(google_items)

    print(f"\n🔗 解码 Google News 真实链接，共 {len(google_items)} 条...")
    ok, fail = 0, 0
    for a in google_items:
        raw_url = a["link"]
        try:
            res = new_decoderv1(raw_url, interval=0.4)
            if isinstance(res, dict) and res.get("status") and res.get("decoded_url"):
                a["link"] = res["decoded_url"]
                ok += 1
            else:
                fail += 1
        except Exception:
            fail += 1
    print(f"   解码完成: 成功 {ok} 条 | 失败 {fail} 条")
    return ok, fail


# =====================================================================
# 全文抓取：curl_cffi (Chrome TLS 指纹) -> trafilatura -> BS4 -> Jina 兜底
# =====================================================================
_thread_local = threading.local()
_sessions_lock = threading.Lock()
_created_sessions = []
_jina_lock = threading.Lock()
_jina_used = 0


def get_thread_fetcher():
    if not hasattr(_thread_local, "fetcher"):
        if HAS_CURL_CFFI:
            s = cffi_requests.Session(impersonate="chrome")
        else:
            s = make_requests_session()
        _thread_local.fetcher = s
        with _sessions_lock:
            _created_sessions.append(s)
    return _thread_local.fetcher


def close_all_thread_fetchers():
    with _sessions_lock:
        for s in _created_sessions:
            try:
                s.close()
            except Exception:
                pass
        _created_sessions.clear()


def extract_text_from_html(html_text, url):
    text = trafilatura.extract(
        html_text,
        url=url,
        include_comments=False,
        include_tables=False,
        no_fallback=False,
        favor_precision=False,
    )
    if text:
        cleaned = " ".join(text.split())
        if is_valid_content(cleaned):
            return cleaned[: config.MAX_CONTENT_CHARS]

    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "iframe", "form"]):
        tag.decompose()
    container = soup.find("article") or soup.find("main") or soup.body
    if container:
        paras = [p.get_text(" ", strip=True) for p in container.find_all("p")]
        joined = " ".join(p for p in paras if len(p) > 35)
        if is_valid_content(joined):
            return joined[: config.MAX_CONTENT_CHARS]

    return ""


def fetch_via_jina(url):
    global _jina_used
    with _jina_lock:
        if _jina_used >= config.JINA_FALLBACK_LIMIT:
            return ""
        _jina_used += 1

    try:
        resp = requests.get(
            f"https://r.jina.ai/{url}",
            headers={"Accept": "text/plain", "X-No-Cache": "true"},
            timeout=15,
        )
        if resp.status_code == 200:
            lines = [
                ln.strip() for ln in resp.text.splitlines()
                if ln.strip() and not ln.startswith(("Title:", "URL Source:", "Markdown Content:"))
            ]
            cleaned = " ".join(lines)
            if is_valid_content(cleaned):
                return cleaned[: config.MAX_CONTENT_CHARS]
    except Exception:
        pass
    return ""


def fetch_single_article(article):
    if article.get("full_content") and is_valid_content(article["full_content"]):
        return article, "rss_fulltext", ""

    url = article.get("link", "")
    domain = urlparse(url).netloc.lower() if url else "unknown"

    if not url or "news.google.com" in domain:
        article["full_content"] = ""
        return article, "google_decode_fail", domain

    fail_reason = "unknown_error"
    try:
        fetcher = get_thread_fetcher()
        resp = fetcher.get(
            url,
            timeout=config.REQUEST_TIMEOUT,
            allow_redirects=True,
            headers={
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "en-ZA,en-US;q=0.9,en;q=0.8",
            },
        )
        final_url = str(resp.url)
        if final_url and "news.google.com" not in final_url:
            article["link"] = final_url
            domain = urlparse(final_url).netloc.lower()

        if resp.status_code == 200:
            extracted = extract_text_from_html(resp.text, article["link"])
            if extracted:
                article["full_content"] = extracted
                article["fetch_method"] = "web_cffi" if HAS_CURL_CFFI else "web_requests"
                return article, "web_success", domain
            fail_reason = "junk_or_too_short"
        elif resp.status_code in (401, 403, 429):
            fail_reason = f"http_{resp.status_code}_blocked"
        else:
            fail_reason = f"http_{resp.status_code}"
    except Exception as e:
        err_name = type(e).__name__.lower()
        fail_reason = "timeout" if "timeout" in err_name else f"net_{err_name}"

    if article.get("relevance_score", 0) >= 3:
        jina_text = fetch_via_jina(article["link"])
        if jina_text:
            article["full_content"] = jina_text
            article["fetch_method"] = "jina_fallback"
            return article, "jina_success", domain

    article["full_content"] = ""
    return article, fail_reason, domain


def fetch_all_full_contents(articles, max_workers):
    global _jina_used
    _jina_used = 0
    total = len(articles)
    if total == 0:
        return articles

    engine = "curl_cffi(Chrome)" if HAS_CURL_CFFI else "requests"
    print(f"\n📖 开始全文抓取，共 {total} 篇 | 引擎={engine} | 并发={max_workers}...")

    results = [None] * total
    status_counter = Counter()
    fail_domains = Counter()

    try:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(fetch_single_article, articles[i]): i
                for i in range(total)
            }
            done = 0
            for future in as_completed(future_map):
                idx = future_map[future]
                try:
                    art, status, domain = future.result()
                    results[idx] = art
                    status_counter[status] += 1
                    if status not in ("rss_fulltext", "web_success", "jina_success"):
                        fail_domains[domain] += 1
                except Exception:
                    results[idx] = articles[idx]
                    status_counter["worker_exception"] += 1
                done += 1
                if done % 15 == 0 or done == total:
                    ok = (
                        status_counter["rss_fulltext"]
                        + status_counter["web_success"]
                        + status_counter["jina_success"]
                    )
                    print(f"  进度 {done}/{total} | 有效全文: {ok} 篇")
    finally:
        close_all_thread_fetchers()

    rss_ok = status_counter["rss_fulltext"]
    web_ok = status_counter["web_success"]
    jina_ok = status_counter["jina_success"]
    total_ok = rss_ok + web_ok + jina_ok
    fail_stats = {
        k: v for k, v in status_counter.items()
        if k not in ("rss_fulltext", "web_success", "jina_success")
    }

    print(
        f"\n📊 全文抓取诊断: 有效 {total_ok}/{total} ({total_ok / max(total, 1) * 100:.0f}%) "
        f"[RSS直出: {rss_ok} | 网页成功: {web_ok} | Jina兜底: {jina_ok}]"
    )
    if fail_stats:
        print(f"   失败分布: {fail_stats}")
        print(f"   失败域名 Top5: {dict(fail_domains.most_common(5))}")

    return [r for r in results if r is not None]


# =====================================================================
# 核心编排
# =====================================================================
def run_scrape_batch(days_google, lookback_hours, dedup_against_history, today_str, max_fetch):
    rss_session = make_rss_session()
    raw_articles = []

    try:
        for src in SOURCES:
            items = None
            if src.get("rss") and lookback_hours <= 72:
                items = scrape_direct_rss(
                    rss_session, src["name"], src["rss"], lookback_hours=lookback_hours
                )
            if not items:
                reason = "无直连RSS" if not src.get("rss") else ("长周期模式" if lookback_hours > 72 else "Direct RSS 空/失败")
                print(f"🔄 [{src['name']}] 切换 Google 源 ({reason})...")
                items = scrape_google_rss(
                    rss_session,
                    src["name"],
                    src["google_query"],
                    days=days_google,
                    lookback_hours=lookback_hours,
                )
            if items:
                raw_articles.extend(items)
    finally:
        rss_session.close()

    if not raw_articles:
        return []

    # 1. 初去重 + 计算电信相关性分数
    scored, seen_raw_links, seen_raw_titles = [], set(), set()
    for a in raw_articles:
        nu = normalize_url(a["link"])
        nt = normalize_title(a["title"])
        if nu in seen_raw_links or is_duplicate_title(nt, seen_raw_titles):
            continue
        seen_raw_links.add(nu)
        seen_raw_titles.add(nt)
        a["relevance_score"] = calc_relevance_score(a)
        scored.append(a)

    # 2. 相关性过滤
    relevant = [a for a in scored if a["relevance_score"] >= config.MIN_RELEVANCE_SCORE]
    if len(relevant) < 10 and scored:
        relevant = sorted(scored, key=lambda x: x["relevance_score"], reverse=True)[:10]

    print(
        f"\n🎯 抓前预筛选: 原始 {len(raw_articles)} 条 -> 初去重 {len(scored)} 条 "
        f"-> 电信相关 {len(relevant)} 条（省去 {len(scored) - len(relevant)} 次无效抓取）"
    )

    # 3. 解码前先做一次历史去重（按直连 URL + 标题）并均衡限量，避免一次性解码上百条触发限流
    hist_urls, hist_titles, hist_count = set(), set(), 0
    if dedup_against_history:
        hist_urls, hist_titles, hist_count = load_history_seen(
            days=config.HISTORY_DAYS, today_str=today_str
        )

    pre_candidates = []
    skipped_history = 0
    for a in relevant:
        nu = normalize_url(a["link"])
        nt = normalize_title(a["title"])
        if (nu and nu in hist_urls) or is_duplicate_title(nt, hist_titles):
            skipped_history += 1
            continue
        pre_candidates.append(a)

    decode_cap = max_fetch + 15
    if len(pre_candidates) > decode_cap:
        pre_candidates = select_balanced_candidates(pre_candidates, decode_cap)

    # 4. 仅解码精选出的 Google News 链接
    decode_google_urls(pre_candidates)

    # 5. 解码后做终极 URL + 标题去重
    final_candidates = []
    seen_urls, seen_titles = set(hist_urls), set(hist_titles)
    pre_candidates.sort(
        key=lambda x: (x["relevance_score"], bool(x.get("full_content"))),
        reverse=True,
    )

    for a in pre_candidates:
        nu = normalize_url(a["link"])
        nt = normalize_title(a["title"])
        if (nu and nu in seen_urls) or is_duplicate_title(nt, seen_titles):
            if nu and nu in hist_urls:
                skipped_history += 1
            continue
        if nu and "news.google.com" not in nu:
            seen_urls.add(nu)
        if nt:
            seen_titles.add(nt)
        final_candidates.append(a)

    if dedup_against_history:
        print(
            f"🧹 跨源与历史去重（参考近 {hist_count} 份历史归档）: "
            f"过滤历史旧闻 {skipped_history} 条 -> 待抓全文 {len(final_candidates)} 条"
        )

    if len(final_candidates) > max_fetch:
        final_candidates = select_balanced_candidates(final_candidates, max_fetch)

    return fetch_all_full_contents(final_candidates, max_workers=config.SCRAPE_WORKERS)


def scrape_all():
    mode = config.REPORT_MODE
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    # 周一自动放宽至 72h，避免南非 B2B 媒体周末停更导致空抓
    is_monday = now.weekday() == 0
    daily_lookback = 72 if is_monday else config.MODE_CONFIG["DAILY"]["lookback_hours"]
    daily_google_days = "3d" if is_monday else "2d"

    print(
        f"🚀 启动爬虫 | 日期: {today_str} | 模式: {mode} | 日常窗口: {daily_lookback}h | "
        f"数据源: {len(SOURCES)} 个 | curl_cffi={HAS_CURL_CFFI} | gnews_decoder={HAS_GNEWS_DECODER}\n"
    )
    if not HAS_CURL_CFFI or not HAS_GNEWS_DECODER:
        print("⚠️ 提示：检测到 curl_cffi 或 googlenewsdecoder 未安装，请确认 requirements.txt 已更新并提交！")

    daily_articles = run_scrape_batch(
        days_google=daily_google_days,
        lookback_hours=daily_lookback,
        dedup_against_history=True,
        today_str=today_str,
        max_fetch=config.MODE_CONFIG["DAILY"]["max_fulltext_fetch"],
    )

    today_merged = []
    if daily_articles:
        today_merged = save_today_history(daily_articles, today_str)
    else:
        today_path = os.path.join(config.HISTORY_DIR, f"{today_str}.json")
        if os.path.exists(today_path):
            with open(today_path, "r", encoding="utf-8") as f:
                today_merged = json.load(f)
            print(f"ℹ️ 今日无新增未归档文章，复用当天已有归档 {len(today_merged)} 条")

    if mode == "DAILY":
        return daily_articles if daily_articles else today_merged

    # WEEKLY / MONTHLY：直接聚合本地历史存档
    history_articles, file_count = load_history_articles(
        days=config.HISTORY_DAYS, today_str=today_str
    )
    print(
        f"\n📚 [{mode}] 本地历史聚合: 读取近 {config.HISTORY_DAYS} 天内 {file_count} 份归档，"
        f"去重后共 {len(history_articles)} 条"
    )

    if file_count < 3:
        print(f"⚠️ 本地历史归档不足 3 份，补充执行 {config.TIME_RANGE} Google 历史抓取...")
        supplement = run_scrape_batch(
            days_google=config.TIME_RANGE,
            lookback_hours=config.LOOKBACK_HOURS,
            dedup_against_history=False,
            today_str=today_str,
            max_fetch=config.MAX_FULLTEXT_FETCH,
        )
        seen_urls = {normalize_url(a["link"]) for a in history_articles}
        for a in supplement:
            nu = normalize_url(a["link"])
            if nu not in seen_urls:
                history_articles.append(a)
                seen_urls.add(nu)
        history_articles.sort(
            key=lambda x: (bool(x.get("full_content")), x.get("relevance_score", 0)),
            reverse=True,
        )

    return history_articles


if __name__ == "__main__":
    data = scrape_all()
    if not data:
        print("❌ 本次抓取最终有效数据为 0 条，中止管道。")
        sys.exit(1)

    with open(config.RAW_NEWS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    ok = sum(1 for a in data if a.get("full_content"))
    print(
        f"\n🎉 爬虫完成！写入 {len(data)} 条至 {config.RAW_NEWS_FILE}，"
        f"有效全文 {ok} 篇 ({ok / max(len(data), 1) * 100:.0f}%)。"
    )
