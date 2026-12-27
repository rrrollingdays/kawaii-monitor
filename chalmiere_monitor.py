#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Chalmiere 日本官网系列、SKU 上新与库存监控
- 走 Shopify 官方 products.json 接口，无需解析 HTML，每轮几个请求扫全站
- variant.available 字段直接给出有货/卖空，精确到颜色
- 支持卖空通知 + 补货通知 + 上新通知 + 折扣/回调通知
- 同时检查日本官网的 Collection 公开，未开售的系列也通知
- 邮件 + Bark 双通道通知（微信已停用）
- 首轮运行仅建立基线，不推送任何通知（避免重建刷屏）
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime, timezone
from html import escape, unescape
from html.parser import HTMLParser
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round

OFFICIAL_ARCHIVE = "https://shop.axesfemme.com/catalog/chalmiere/specialarchive.html"
OFFICIAL_SERIES_STATE = "_official_series"
SMTP_SERVER = "smtp.gmail.com"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")


# —— 邮件收件人黑名单 ——
# rrrollingdays@gmail.com 不再接收任何监控邮件（其他收件人不受影响）。
# 过滤后若无人可发，退化为只发给 SMTP 发信账号自己，避免"无收件人"报错。
BLOCKED_EMAILS = {"rrrollingdays@gmail.com"}

def resolve_recipients():
    rcp = [x.strip() for x in EMAIL_TO.split(",") if x.strip()]
    rcp = [x for x in rcp if x.lower() not in BLOCKED_EMAILS]
    if not rcp and SMTP_USER:
        rcp = [SMTP_USER]
    return rcp
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
ENABLE_WECHAT = False     # 微信推送总开关（当前停用，改为 True 恢复）
BARK_URL = os.environ.get("BARK_URL", "").rstrip("/")
REQUEST_TIMEOUT = 20
PAGE_DELAY = 2            # 翻页间隔（秒），礼貌抓取
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
# HTTP headers for the public Japanese catalog
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/chalmiere_state.json")

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("monitor")

# ======================== 通知 ========================
def send_email(subject, body_html):
    recipients = resolve_recipients()
    if not SMTP_USER or not SMTP_PASSWORD or not recipients:
        return False
    msg = MIMEMultipart("alternative")
    msg["From"] = SMTP_USER; msg["To"] = ", ".join(recipients); msg["Subject"] = subject
    msg.attach(MIMEText(re.sub(r'<[^>]+>', '', body_html), "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    ctx = ssl.create_default_context()
    for attempt in range(2):
        for port in [587, 465]:
            try:
                if port == 587:
                    with smtplib.SMTP(SMTP_SERVER, 587, timeout=25) as s:
                        s.ehlo(); s.starttls(context=ctx); s.ehlo()
                        s.login(SMTP_USER, SMTP_PASSWORD)
                        s.sendmail(SMTP_USER, recipients, msg.as_string())
                else:
                    with smtplib.SMTP_SSL(SMTP_SERVER, 465, context=ctx, timeout=25) as s:
                        s.login(SMTP_USER, SMTP_PASSWORD)
                        s.sendmail(SMTP_USER, recipients, msg.as_string())
                logger.info(f"邮件已发送: {subject} | 收件人: {', '.join(recipients)}")
                return True
            except Exception as e:
                logger.warning(f"端口{port}失败: {type(e).__name__}: {e}")
        if attempt == 0:
            logger.warning("587/465 两端口均失败，8s 后整体重试")
            time.sleep(8)
    logger.error("邮件发送失败（重试后仍失败）")
    return False

def send_wechat(title, desp):
    # 微信推送已停用（Server酱）。如需恢复，把 ENABLE_WECHAT 改回 True 即可。
    if not ENABLE_WECHAT:
        return False
    if not SERVERCHAN_KEY:
        return False
    url = f"https://sctapi.ftqq.com/{SERVERCHAN_KEY}.send"
    data = urlencode({"title": title[:32], "desp": desp}).encode("utf-8")
    try:
        with urlopen(Request(url, data=data, method="POST"), timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 0:
                logger.info(f"微信推送已发送: {title}")
                return True
            logger.error(f"微信推送失败: {r.get('message')}")
    except Exception as e:
        logger.error(f"微信推送失败: {e}")
    return False
def send_bark(title, desp):
    if not BARK_URL:
        logger.warning("Bark 未配置，跳过")
        return False
    text = re.sub(r"<[^>]+>", "", desp)
    text = text.replace("**", "").replace("### ", "")[:900]
    payload = {"title": title[:60], "body": text, "group": "kawaii-monitor", "level": "timeSensitive"}
    try:
        req = Request(BARK_URL, data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json; charset=utf-8"})
        with urlopen(req, timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 200:
                logger.info(f"Bark 推送已发送: {title}")
                return True
            logger.error(f"Bark 推送失败: {r.get('message')}")
    except Exception as e:
        logger.error(f"Bark 推送失败: {e}")
    return False

def official_url(value):
    url = urlsplit(urljoin(OFFICIAL_ARCHIVE, unescape(value)))
    if url.hostname != "shop.axesfemme.com" or url.scheme not in ("http", "https"):
        raise ValueError("官网系列链接离开 axes femme")
    return urlunsplit(url._replace(scheme="https", fragment=""))


def fetch_official_html(url):
    request = Request(official_url(url), headers=BASE_HEADERS)
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        if urlsplit(response.geturl()).hostname != "shop.axesfemme.com":
            raise ValueError("官网目录重定向到其他站点")
        return response.read().decode("utf-8-sig")


def official_series_cards(page, now):
    start = page.index("Chalmiere Debut&nbsp;")
    end = page.index("function escapeAttr", start)
    cards = {}
    fields = re.compile(
        r"""(yearKey|volText|titleText|href|img|publishDate)\s*:\s*(["'])(.*?)\2""",
        re.S,
    )
    for body in re.findall(r"\{([^{}]*?\btitleHtml:[^{}]*?)\}", page[start:end], re.S):
        values = {key: value for key, _, value in fields.findall(body)}
        if not all(key in values for key in ("yearKey", "volText", "titleText", "href", "img")):
            raise ValueError("官网系列卡片字段不完整")
        volume = values["volText"]
        label = volume if re.fullmatch(r"Collection vol\.\d+", volume, re.I) else f"{volume}:{values['titleText']}"
        key = f"{values['yearKey']}:{label}"
        publish_date = values.get("publishDate")
        if publish_date and now < datetime.fromisoformat(publish_date):
            continue
        if key in cards:
            raise ValueError("官网系列卡片身份重复")
        cards[key] = {
            "name": unescape(values["titleText"]),
            "url": official_url(values["href"]),
            "image": official_url(values["img"]),
        }
    if not cards:
        raise ValueError("未识别到已公开的 Chalmiere 系列")
    return cards


OFFICIAL_CODE = re.compile(r"/brandproduct/[^/]+/0/([A-Za-z0-9]+)(?:/|$)", re.I)


class OfficialProductGrid(HTMLParser):
    def __init__(self):
        super().__init__()
        self.codes = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        if "productlist__item--link" not in (attrs.get("class") or "").split():
            return
        href = attrs.get("href")
        if href:
            match = OFFICIAL_CODE.search(urlsplit(official_url(href)).path)
            if match:
                self.codes[match[1].upper()] = None


def official_series_codes(url, fetch):
    location = urlsplit(url)
    direct = OFFICIAL_CODE.search(location.path)
    if direct:
        return [direct[1].upper()]
    if not location.path.lower().endswith("/productlist.aspx"):
        return []
    codes = {}
    for page_number in range(1, 11):
        query = [(k, v) for k, v in parse_qsl(location.query, keep_blank_values=True) if k != "pno"]
        if page_number > 1:
            query.append(("pno", str(page_number)))
        page = fetch(urlunsplit(location._replace(query=urlencode(query))))
        counts = set(re.findall(r"全\s*(\d+)\s*件\s*\(\s*(\d+)\s*/\s*(\d+)\s*\)", page))
        if len(counts) != 1:
            raise ValueError("官网系列商品页无法核实分页")
        total, current, last = map(int, counts.pop())
        grid = OfficialProductGrid()
        grid.feed(page)
        if current != page_number or codes.keys() & grid.codes.keys():
            raise ValueError("官网系列商品页重复或错页")
        codes.update(grid.codes)
        if current == last:
            if len(codes) != total:
                raise ValueError("官网系列货号数与页面总数不符")
            return list(codes)
    raise ValueError("官网系列商品页超过抓取上限")


def notify_official_series(series):
    names = "、".join(escape(card["name"]) for card in series)
    subject = f"[Chalmiere] 日本官网系列公开：{names}"
    lines = []
    for card in series:
        codes = "、".join(card["codes"]) or "货号清单以官网为准"
        lines.append(f"""<p><a href="{escape(card["url"], quote=True)}">{escape(card["name"])}</a> · {escape(codes)}</p>""")
    body = "<html><body><h2>Chalmiere 日本官网系列公开</h2>" + "".join(lines) + "</body></html>"
    message = "\n".join(f"{card['name']}\n{'、'.join(card['codes'])}\n{card['url']}" for card in series)
    email_sent = send_email(subject, body)
    bark_sent = send_bark(subject, message)
    return email_sent or bark_sent


def check_official_series(previous, *, now=None, fetch=fetch_official_html, notify=notify_official_series):
    now = now or datetime.now(timezone.utc)
    cards = official_series_cards(fetch(OFFICIAL_ARCHIVE), now)
    previous_series = previous.get(OFFICIAL_SERIES_STATE)
    if previous_series is None:
        logger.info("官网系列基线已建立：%d 个已公开系列，历史系列不推送", len(cards))
        return {"seen": sorted(cards), "codes": []}

    seen = set(previous_series["seen"])
    codes = set(previous_series["codes"])
    new_series = {key: card for key, card in cards.items() if key not in seen}
    if not new_series:
        logger.info("官网系列无新增：已公开 %d 个", len(cards))
        return previous_series

    for card in new_series.values():
        try:
            card["codes"] = official_series_codes(card["url"], fetch)
        except Exception:
            logger.exception("官网系列商品清单暂不可读：%s", card["name"])
            card["codes"] = []
    logger.info("官网新公开系列：%s", "、".join(card["name"] for card in new_series.values()))
    if not notify(list(new_series.values())):
        logger.error("官网系列通知未送达，下轮保留重试")
        return previous_series
    seen.update(new_series)
    codes.update(code.lower() for card in new_series.values() for code in card["codes"])
    return {"seen": sorted(seen), "codes": sorted(codes)}


# ======================== 状态管理 ========================
def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return {}

def save_state(state):
    temporary = f"{STATE_FILE}.tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(temporary, STATE_FILE)

# ======================== 日本官网商品库存 ========================
JP_CATALOG = ("https://shop.axesfemme.com/Form/Product/ProductList.aspx"
              "?bid=chalmiere&dpcnt=60&shop=0&sort=07&udns=0")
JP_STATE_KEY = "_japan_online_v1"
CATALOG_COUNT = re.compile(r"全\s*(\d+)\s*件\s*\(\s*(\d+)\s*/\s*(\d+)\s*\)")
VARIATION = re.compile(r"""<li\b(?=[^>]*\bclass\s*=\s*["'][^"']*\bmultiVariation__inner\b)[^>]*>.*?</li\s*>""", re.I | re.S)
LABELS = {"NEW": "商品上新", "NEW_SKU": "新增SKU", "RESTOCK": "SKU补货",
          "SOLD_OUT": "SKU卖空", "SALE": "商品降价", "PRICE_UP": "商品涨价"}
ICON = {"NEW": "🆕", "NEW_SKU": "🆕", "RESTOCK": "📦",
        "SOLD_OUT": "🚨", "SALE": "📉", "PRICE_UP": "📈"}


class JapanGrid(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "a" or "productlist__item--link" not in (attrs.get("class") or "").split():
            return
        href = attrs.get("href")
        if not href:
            return
        u = official_url(href)
        path = urlsplit(u).path
        m = re.search(r"/brandproduct/chalmiere/0/([a-z0-9]+)(?:/|$)", path, re.I)
        if m:
            self.urls.setdefault(m[1].upper(), u)


def japan_catalog(fetch=fetch_official_html):
    products = {}
    total_expected = None
    for page in range(1, 21):
        html = fetch(f"{JP_CATALOG}&pno={page}")
        counts = set(CATALOG_COUNT.findall(html))
        if len(counts) != 1:
            raise ValueError("日本站商品列表没有可靠分页标记")
        total, current, last = map(int, counts.pop())
        total_expected = total if total_expected is None else total_expected
        grid = JapanGrid()
        grid.feed(html)
        if not grid.urls or page != current or total != total_expected or products.keys() & grid.urls.keys():
            raise ValueError(f"日本站商品目录分页不完整或重复：{page}/{last}")
        products.update(grid.urls)
        if current == last:
            if len(products) != total:
                raise ValueError(f"日本站目录计数不符：{len(products)}/{total}")
            return products
    raise ValueError("日本站目录超出分页上限")


def clean_text(fragment):
    return " ".join(unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def marked_text(fragment, cls):
    found = re.search(r'<(?:p|span)\b[^>]*class=["\'][^"\']*\b' + re.escape(cls) +
                      r'\b[^"\']*["\'][^>]*>(.*?)</(?:p|span)>', fragment, re.I | re.S)
    return clean_text(found[1]) if found else ""


class VariationControls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.carts = []
        self.image = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("id") or a.get("name") or ""
        if tag == "input" and a.get("type") == "hidden":
            for suffix in ("hfProductId", "hfVariationId", "htArrivalMailKbn"):
                if name.endswith(suffix):
                    self.fields[suffix] = a.get("value") or ""
        if tag in ("a", "button", "input") and re.search(r"rAddCartVariationList.*(?:lbCartAddVariationList|btnCartAddVariationList)$", name):
            inactive = (("disabled" in a) or a.get("aria-disabled") == "true"
                        or re.search(r"\b(?:disabled|_disabled)\b", a.get("class") or "")
                        or re.search(r"display\s*:\s*none", a.get("style") or "", re.I))
            if not inactive and (tag != "a" or "__doPostBack" in (a.get("href") or "")):
                self.carts.append(name)
        if tag == "img" and "/Contents/ProductImages/" in (a.get("src") or "") and not self.image:
            self.image = official_url(a["src"])


def parse_japan_product(code, url, html):
    url = official_url(url)
    name = re.search(r'<h3\b[^>]*class=["\'][^"\']*\bproductName\b[^"\']*["\'][^>]*>(.*?)</h3>', html, re.I | re.S)
    if not name:
        raise ValueError("不是可识别的日本站商品页")
    variants = {}
    sizes = set()
    blocks = VARIATION.findall(html)
    for block in blocks:
        controls = VariationControls()
        controls.feed(block)
        key = controls.fields.get("hfVariationId", "")
        color, size = marked_text(block, "variationName"), marked_text(block, "_valText")
        if (controls.fields.get("hfProductId") != code or not re.fullmatch(re.escape(code) + r"\d+", key)
                or not color or not size or key in variants or (color, size) in sizes):
            raise ValueError(f"日本站规格无法确认：{code}")
        sizes.add((color, size))
        stock = marked_text(block, "_stockText")
        soldout = bool(re.search(r"SOLD\s*OUT|在庫なし|在庫切れ|完売|販売終了", stock, re.I))
        if controls.carts and not soldout:
            buyable = True
        elif soldout and not controls.carts:
            buyable = False
        else:
            # 上线前、仅发售提醒、模板不明均保持未知；仍记录其真实规格身份。
            buyable = None
        variants[key] = {"label": f"{color} / {size}", "buyable": buyable, "image": controls.image}
    if not variants:
        raise ValueError(f"日本站没有可确认的规格表：{code}")
    result = {"name": clean_text(name[1]), "url": url, "variants": variants}
    for prefix, key in [("_after", "price"), ("_before", "compare")]:
        block = re.search(r'<p\b[^>]*class=["\'][^"\']*\bproductPrice\s+' + prefix +
                          r'\b[^"\']*["\'][^>]*>(.*?)</p>', html, re.I | re.S)
        value = re.sub(r"\D", "", marked_text(block[1], "_price")) if block else ""
        result[key] = int(value) if value else 0
    return result


def product_events(code, before, after, suppress_new=False):
    def event(kind, sku="", image="", variant_id="", **extra):
        return {"type": kind, "name": after["name"], "code": code, "sku": sku,
                "image": image, "url": after["url"], "variant": variant_id, **extra}

    if before is None:
        if suppress_new:
            return []
        return [event("NEW", "、".join(v["label"] for v in after["variants"].values()))]
    events = []
    for key, cur in after["variants"].items():
        old = before["variants"].get(key)
        if old is None:
            state = {True: "可购", False: "售罄", None: "暂不可核实"}[cur["buyable"]]
            events.append(event("NEW_SKU", cur["label"], cur["image"], key, note=state))
        elif type(old["buyable"]) is bool and type(cur["buyable"]) is bool and old["buyable"] != cur["buyable"]:
            kind = "RESTOCK" if cur["buyable"] else "SOLD_OUT"
            events.append(event(kind, cur["label"], cur["image"], key))
    old_price, price = before.get("price", 0), after.get("price", 0)
    if old_price and price and old_price != price:
        events.append(event("SALE" if price < old_price else "PRICE_UP",
                            note=f"¥{old_price:,} → ¥{price:,}"))
    return events


def send_japan_alerts(kind, batch):
    e = batch[0]
    if len(batch) == 1:
        subject = f"{ICON[kind]} [chalmiere] {LABELS[kind]}: {e['name']}（货号{e['code']}）"
    else:
        subject = f"{ICON[kind]} [chalmiere] {len(batch)} 个{LABELS[kind]}"
    if kind == "NEW_SKU":
        subject = subject.replace("新增SKU", "新增SKU上新")
    lines = []
    for e in batch:
        suffix = f"（{e['note']}）" if e.get("note") else ""
        label = f"{e['name']}｜货号 {e['code']}｜{e['sku']}{suffix}"
        image = f'<img width="100" src="{escape(e["image"], quote=True)}">' if e["image"] else ""
        lines.append(f'<p>{image}<a href="{escape(e["url"], quote=True)}">{escape(label)}</a></p>')
    sent = send_email(subject, "<html><body><p>日本官网</p>" + "".join(lines) + "</body></html>")
    if sent or not (SMTP_USER and SMTP_PASSWORD):
        bark = send_bark(subject, "\n".join(f"{e['code']} {e['sku']} {e.get('note', '')}\n{e['url']}" for e in batch))
        return sent or bark
    return False


def load_japan_snapshot(catalog, fetch=fetch_official_html, workers=3):
    from concurrent.futures import ThreadPoolExecutor
    def one(entry):
        code, url = entry
        try:
            return code, parse_japan_product(code, url, fetch(url))
        except Exception as exc:
            logger.warning("跳过当前无法核实的规格表：%s (%s)", code, type(exc).__name__)
            return code, None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return {code: result for code, result in pool.map(one, catalog.items()) if result is not None}


# The live axes femme invalid-product route currently redirects to generic
# Form/Error.aspx ("システムエラーが発生しました。システム管理者に連絡してください。").
# Generic system errors are never evidence of a withdrawn product.
# Accept only an explicit product-specific message in the official error panel.
ERROR_MESSAGE = re.compile(r'<div\b[^>]*class=["\'][^"\']*\bdvErrorContents\b[^"\']*["\'][^>]*>(.*?)</div>', re.S | re.I)
PRODUCT_ABSENT = re.compile(r"^(?:お探しの|指定された|該当の|こちらの|この)?商品(?:は|が)(?:現在)?(?:存在しません|見つかりません|販売終了(?:しました|となりました)|販売を終了しました|お取り扱いを終了しました)[。！!]?$")


def classify_japan_delist(code, url, status, final_url, html):
    """Distinguish a precise official product error from generic errors/redirects."""
    original, actual = urlsplit(official_url(url)), urlsplit(final_url)
    if actual.scheme != "https" or actual.hostname != original.hostname:
        return "UNKNOWN"
    if status not in (200, 404, 410):
        return "UNKNOWN"
    if not (actual.path == original.path or actual.path.lower() == "/form/error.aspx"):
        return "UNKNOWN"
    # Healthy product parsing includes exact official code and real SKU controls.
    if status == 200 and actual.path == original.path:
        try:
            parse_japan_product(code, url, html)
            return "LIVE"
        except ValueError:
            pass
    messages = [clean_text(x) for x in ERROR_MESSAGE.findall(html)]
    if len(messages) == 1 and PRODUCT_ABSENT.fullmatch(messages[0]):
        return "DELISTED"
    return "UNKNOWN"


def probe_delist(candidate):
    url = official_url(candidate["url"])
    if not re.search(r"/brandproduct/chalmiere/0/" + re.escape(candidate["code"]) + r"(?:/|$)",
                     urlsplit(url).path, re.I):
        return "UNKNOWN"
    req = Request(url, headers=BASE_HEADERS)
    try:
        with urlopen(req, timeout=REQUEST_TIMEOUT) as response:
            return classify_japan_delist(candidate["code"], url, response.status,
                                          response.geturl(), response.read().decode("utf-8-sig", errors="replace"))
    except HTTPError as exc:
        try:
            if exc.code in (404, 410):
                return classify_japan_delist(candidate["code"], url, exc.code,
                                              exc.geturl(), exc.read().decode("utf-8-sig", errors="replace"))
        except (OSError, ValueError):
            pass
    except (OSError, ValueError):
        pass
    return "UNKNOWN"


def delist_candidates(previous, catalog):
    return {code: {"code": code, "name": item["name"], "url": item["url"],
                   "skus": [f"{v['label']}（{vid}）" for vid, v in item["variants"].items()]}
            for code, item in (previous or {}).get("products", {}).items()
            if code not in catalog and any(v.get("buyable") is True for v in item.get("variants", {}).values())}


def reconcile_japan(previous, current, official_codes=(), catalog_codes=()):
    baseline = not previous
    products = dict(previous.get("products", {})) if previous else {}
    pending = dict(previous.get("pending", {})) if previous else {}
    baseline_unparsed = (set(previous.get("baseline_unparsed", [])) if previous
                         else set(catalog_codes) - current.keys())
    withdrawn = confirmed_keys(previous or {})
    for code, result in current.items():
        before = products.get(code)
        if before and code in withdrawn:
            before = {**before, "variants": {vid: {**variant, "buyable": False}
                                              for vid, variant in before["variants"].items()}}
        if not baseline:
            for event in product_events(code, before, result, code.lower() in official_codes or code in baseline_unparsed):
                group = "stock" if event["type"] in ("RESTOCK", "SOLD_OUT") else (
                    "price" if event["type"] in ("SALE", "PRICE_UP") else event["type"])
                pending[f"{code}:{event['variant']}:{group}"] = event
        if before:
            variants = dict(before["variants"])
            for key, v in result["variants"].items():
                if key not in variants or v["buyable"] is not None:
                    variants[key] = v
            result = {**result, "variants": variants,
                      "price": result["price"] or before.get("price", 0)}
        products[code] = result
        baseline_unparsed.discard(code)
    # 规格缺失或未知不算售罄。通知失败后只重试仍能在本轮官网复核的通知。
    return {"products": products, "pending": pending, "baseline_unparsed": sorted(baseline_unparsed)}


def deliver_japan_pending(pending, current, notify=send_japan_alerts):
    for kind in LABELS:
        batch = {}
        for key, event in pending.items():
            if event["type"] != kind or event["code"] not in current:
                continue
            variant_id = event["variant"]
            variant = current[event["code"]]["variants"].get(variant_id)
            if kind == "NEW_SKU":
                if variant is None:
                    continue
                state = {True: "可购", False: "售罄", None: "暂不可核实"}[variant["buyable"]]
                event = {**event, "note": state}
            if kind in ("RESTOCK", "SOLD_OUT"):
                if f"{event['code']}:{variant_id}:NEW_SKU" in pending:
                    continue
                if not variant or variant["buyable"] is not (kind == "RESTOCK"):
                    continue
            batch[key] = event
        if batch and notify(kind, list(batch.values())):
            for key in batch:
                del pending[key]


def check_japan_stock(state, *, dry_run=False):
    previous = state.get(JP_STATE_KEY)
    def save_invalidated(new_jp_state):
        state[JP_STATE_KEY] = new_jp_state
        save_state(state)
    try:
        catalog = japan_catalog()
        current = load_japan_snapshot(catalog)
        if len(current) < max(1, len(catalog) * 0.85):
            raise ValueError(f"日本站规格读取覆盖率不足：{len(current)}/{len(catalog)}；不报警、不改基线")
    except Exception:
        if not dry_run and previous is not None:
            invalidate_round(previous, save_invalidated)
        raise
    if dry_run:
        logger.info("日本站只读验证：%d/%d 商品、%d 规格；无邮件、无状态写入",
                    len(current), len(catalog), sum(len(v["variants"]) for v in current.values()))
        return
    updated = reconcile_japan(previous, current, set(state.get(OFFICIAL_SERIES_STATE, {}).get("codes", [])), catalog.keys())
    state[JP_STATE_KEY] = updated
    # 不继承旧海外站状态；第一次只建日本站基线。
    if previous is None:
        logger.info("日本站库存基线：%d/%d 商品、%d 规格，不重发历史通知",
                    len(current), len(catalog), sum(len(v["variants"]) for v in current.values()))
    if previous is not None:
        candidates = delist_candidates(previous, catalog)
        reconcile_delists(previous, updated, live_keys=current.keys(), candidates=candidates,
                          probe=probe_delist, send_email=send_email, brand="chalmiere",
                          logger=logger)
        # Obsolete unsent stock/price events must not fire after a confirmed
        # entire-style withdrawal. Newly recovered variants produce fresh events.
        confirmed = confirmed_keys(updated)
        for key, event in list(updated["pending"].items()):
            if event["code"] in confirmed:
                del updated["pending"][key]
    deliver_japan_pending(updated["pending"], current)
    save_state(state)
    logger.info("日本站商品规格复核 %d/%d；待送达 %d 条", len(current), len(catalog), len(updated["pending"]))

def main():
    if "--check-official-series" in sys.argv:
        cards = official_series_cards(fetch_official_html(OFFICIAL_ARCHIVE), datetime.now(timezone.utc))
        latest = next(reversed(cards.values()))
        logger.info("官网已公开 %d 个系列，目录末条：%s，货号 %s",
                    len(cards), latest["name"], "、".join(official_series_codes(latest["url"], fetch_official_html)))
        return
    if "--check-japan-stock" in sys.argv:
        check_japan_stock({}, dry_run=True)
        return
    state = load_state()
    try:
        official_series = check_official_series(state)
        if official_series != state.get(OFFICIAL_SERIES_STATE):
            state[OFFICIAL_SERIES_STATE] = official_series
            save_state(state)
    except Exception:
        logger.exception("日本官网系列检查失败，保留已见记录")
    check_japan_stock(state)


if __name__ == "__main__":
    main()
