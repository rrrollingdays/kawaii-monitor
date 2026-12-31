#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LIZ LISA (tokyokawaiilife.jp) 卖空/补货/上新监控脚本
- 解析商品页 SKU 卖空状态
- 支持卖空通知 + 补货通知 + 上新通知
- 分批扫描防限流 + 429 自动退避重试
- 状态合并保存 + 重建期不刷屏
- 邮件 + 微信双通道通知
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from html import unescape
from html.parser import HTMLParser
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from delist_html_evidence import fetch_evidence, evidence_kind

CATEGORY_URLS = [
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-items",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-dresses",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-tops",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-bottoms",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-outers",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-shoes",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-bags",
    "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/c/all-goods",
]
PRODUCT_URL_TEMPLATE = "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/{}"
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
MAX_WORKERS = 5         # 并发抓取数（调低防限流）
MAX_PER_RUN = 100       # 每轮最多扫描的商品数（分批防限流）
REQUEST_TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/monitor_state.json")
DISCOVERY_COMPLETE = False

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

EVENT_SENDERS = {"NEW": "_notify_new", "SALE": "_notify_sale", "PRICE_UP": "_notify_priceup",
                 "SOLD_OUT": "_notify_soldout", "RESTOCK": "_notify_restock"}

def notify_events(events):
    """Return successful event classes; a class is acknowledged only by SMTP."""
    sent = set()
    for kind, handler in EVENT_SENDERS.items():
        batch = [e for e in events if e.get("type") == kind]
        if batch:
            try:
                if globals()[handler](batch) is True:
                    sent.add(kind)
            except Exception:
                logger.exception("通知失败：%s", kind)
    return sent

def flush_outbox(state):
    queued = state.get("_event_outbox", [])
    if queued:
        sent = notify_events(queued)
        state["_event_outbox"] = [e for e in queued if e.get("type") not in sent]
        save_state(state)

def _notify_sale(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📉 [lizlisa] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[lizlisa]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [lizlisa] {len(events)} 个商品限时折扣"
        title = f"[lizlisa]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [lizlisa] 限时折扣</h2><p>{len(events)} 个商品降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [lizlisa] 限时折扣\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（-{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_priceup(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📈 [lizlisa] 回调: {e['product_name']} +{e['discount']}"
        title = f"[lizlisa]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [lizlisa] {len(events)} 个商品价格回调"
        title = f"[lizlisa]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [lizlisa] 价格回调</h2><p>{len(events)} 个商品涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [lizlisa] 价格回调\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（+{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_soldout(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🚨 [lizlisa] 卖空: {e['product_name']} - {e['sku']}"
        title = f"[lizlisa]卖空:{e['product_name'][:15]}"
    else:
        subject = f"🚨 [lizlisa] {len(events)} 个SKU卖空"
        title = f"[lizlisa]{len(events)}个SKU卖空"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e74c3c;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [lizlisa] 商品卖空告警</h2><p>{len(events)} 个SKU卖空:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [lizlisa] 卖空告警\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_restock(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [lizlisa] 补货: {e['product_name']} - {e['sku']}"
        title = f"[lizlisa]补货:{e['product_name'][:15]}"
    else:
        subject = f"📦 [lizlisa] {len(events)} 个SKU补货"
        title = f"[lizlisa]{len(events)}个SKU补货"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📦 [lizlisa] 补货通知</h2><p>{len(events)} 个SKU已补货上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [lizlisa] 补货通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [lizlisa] 上新: {e['product_name']}"
        title = f"[lizlisa]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [lizlisa] {len(events)} 个商品上新"
        title = f"[lizlisa]{len(events)}个上新"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e67e22;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [lizlisa] 上新通知</h2><p>{len(events)} 个新商品上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [lizlisa] 上新通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent
# ======================== 抓取与解析 ========================
class PurchaseControls(HTMLParser):
    """Recognise Japanese FutureShop per-variant controls, not gallery or page buttons."""

    def __init__(self, number):
        super().__init__()
        self.number = number
        self.buy = set()
        self.unavailable = set()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        style = attrs.get("style") or ""
        if ("hidden" in attrs or "disabled" in attrs or attrs.get("aria-hidden") == "true"
                or re.search(r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", style, re.I)):
            return
        if tag == "input" and attrs.get("type", "").lower() == "image":
            variant = re.fullmatch(r"varno_(\d+_\d+)", attrs.get("name", ""))
            src = urlsplit(attrs.get("src", "")).path.rsplit("/", 1)[-1]
            if variant and src == "AdditionalImageInCartButton.gif" and attrs.get("alt") == "カートに入れる":
                if attrs.get("aria-disabled") == "true":
                    self.unavailable.add(variant[1])
                else:
                    self.buy.add(variant[1])
        elif tag == "a":
            link = urlsplit(attrs.get("href", ""))
            query = parse_qs(link.query)
            variant = query.get("variation", [""])[0]
            if (link.path.endswith("/ArrivalInformationEntry.html")
                    and query.get("goods") == [self.number]
                    and re.fullmatch(r"\d+_\d+", variant)):
                self.unavailable.add(variant)


def cell_text(markup):
    return unescape(re.sub(r"<[^>]+>", "", markup)).strip()


def parse_purchase_rows(html, number):
    table = re.search(
        r'<table\b[^>]*class=["\'][^"\']*\bFS2_additional_image_tableVariation_table\b[^"\']*["\'][^>]*>(.*?)</table\s*>',
        html, re.IGNORECASE | re.DOTALL,
    )
    if not table or not re.fullmatch(r"\d+-\d+-\d+", number):
        return []
    size = ""
    rows = {}
    for match in re.finditer(r"<tr\b[^>]*>(.*?)</tr\s*>", table[1], re.IGNORECASE | re.DOTALL):
        row = match[1]
        heading = re.search(r"<th\b[^>]*>(.*?)</th\s*>", row, re.IGNORECASE | re.DOTALL)
        if heading and cell_text(heading[1]):
            size = cell_text(heading[1])
        cells = re.findall(r"<td\b[^>]*>(.*?)</td\s*>", row, re.IGNORECASE | re.DOTALL)
        if not cells or not size:
            continue
        colour = cell_text(cells[0])
        sold_label = r"\bSOLD\s*OUT\b|売り切れ|在庫切れ|在庫なし|売切れ"
        colour = re.sub(r"\s*[/／]?\s*(?:" + sold_label + r").*$", "", colour, flags=re.IGNORECASE).strip()
        if not colour:
            continue
        controls = PurchaseControls(number)
        controls.feed("".join(cells[1:]))
        unavailable = bool(controls.unavailable or re.search(
            sold_label, " ".join(cell_text(cell) for cell in cells), re.IGNORECASE
        ))
        # No positive evidence (or conflicting controls) means unknown, not a stock event.
        variants = controls.buy | controls.unavailable
        status = (None if len(variants) > 1 or (controls.buy and unavailable)
                  else False if controls.buy else True if unavailable else None)
        key = (colour, size)
        rows[key] = status if key not in rows else None
    single_free = {size.casefold() for _, size in rows} == {"free"}
    return [{"name": colour if single_free else f"{colour} / {size}", "colour": colour,
             "sold_out": status} for (colour, size), status in rows.items()]


def parse_product(html):
    m = re.search(r'<h1[^>]*itemTitle[^>]*>(.*?)</h1>', html, re.DOTALL)
    name = m.group(1).strip() if m else ""
    m2 = re.search(r'商品番号\s*　\s*(.*?)</p>', html, re.DOTALL)
    num = m2.group(1).strip() if m2 else ""
    skus = parse_purchase_rows(html, num)
    # 提取价格（FS2_itemPrice_area 区域；打折时通常有原价+现价两个数字）
    price_info = {"price": 0, "compare": 0}
    pm = re.search(r'<div class="FS2_itemPrice_area">(.*?)</div>', html, re.DOTALL)
    if pm:
        nums = [int(n.replace(",", "")) for n in re.findall(r'\d{1,3}(?:,\d{3})+|\d{3,}', pm.group(1))]
        nums = [n for n in nums if n >= 100]   # 过滤积分等小数字
        if len(nums) == 1:
            price_info["price"] = nums[0]
        elif len(nums) >= 2:
            price_info["compare"], price_info["price"] = nums[0], nums[-1]

    # 提取商品主图（模特图）
    image = ""
    img_m = re.search(r'https://lizlisaadmin\.fs-storage\.jp/fs2cabinet/[^"\'<>\s]*-m-01-ds\.[^"\'<>\s]+', html)
    if img_m:
        image = img_m.group(0).replace("-ds.", "-pl.")
    # 提取每个颜色对应的图片（s-type 图片的 alt 属性包含颜色名）
    color_images = {}
    for m in re.finditer(r'<img[^>]*src="(https://lizlisaadmin\.fs-storage\.jp/fs2cabinet/[^"\'<>]*-s-\d+-ds\.jpg)"[^>]*alt="([^"]+)"', html):
        img_url = m.group(1)
        color_name = m.group(2).strip()
        if color_name and color_name not in color_images:
            color_images[color_name] = img_url.replace("-ds.", "-pl.")
    return {"name": name, "number": num, "image": image, "color_images": color_images, "skus": skus, "price_info": price_info}

def fetch_page(url):
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.9"})
    with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        raw = resp.read()
    try:
        return raw.decode("Shift_JIS")
    except:
        return raw.decode("utf-8", errors="replace")

def fetch_page_with_retry(url, retries=4, base_delay=5):
    """带 429 退避重试的抓取"""
    for attempt in range(1, retries + 1):
        try:
            return fetch_page(url)
        except HTTPError as e:
            if e.code == 429 and attempt < retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(f"429 限流，{delay}s 后重试 ({attempt}/{retries}): {url}")
                time.sleep(delay)
                continue
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))
                continue
            raise

def discover_product_urls():
    global DISCOVERY_COMPLETE
    DISCOVERY_COMPLETE = True
    product_ids = set()
    for cat_url in CATEGORY_URLS:
        page = 1
        while True:
            url = cat_url if page == 1 else f"{cat_url}/1/{page}"
            try:
                html = fetch_page_with_retry(url)
                ids = re.findall(r'lizlisaadmin/[a-z_-]+/(\d+-\d+-\d+)', html)
                if not ids:
                    DISCOVERY_COMPLETE = False
                    break
                before = len(product_ids)
                product_ids.update(ids)
                if len(product_ids) == before and page > 1:
                    DISCOVERY_COMPLETE = False
                    break
                pager = re.search(r'(\d+) 件中.*?(\d+)-(\d+) 件表示', html)
                if pager:
                    if int(pager.group(3)) >= int(pager.group(1)):
                        break
                else:
                    break
                page += 1
            except Exception as e:
                DISCOVERY_COMPLETE = False
                logger.warning(f"抓取分类页失败: {url} → {e}")
                break
    urls = [PRODUCT_URL_TEMPLATE.format(pid) for pid in sorted(product_ids)]
    logger.info(f"发现 {len(urls)} 个商品")
    return urls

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
    temporary = STATE_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, STATE_FILE)
def observed_skus(info):
    return {sku["name"]: sku["sold_out"] for sku in info.get("skus", [])
            if type(sku["sold_out"]) is bool}


def merge_observations(previous, current, name):
    # Version per SKU: old defaults were not real stock evidence. Seed silently
    # on first reliable observation, and don't overwrite a known value with unknown.
    verified = set(previous.get("purchase_controls_v2", []))
    before = previous.get("skus", {})
    changes = [(key, "SOLD_OUT" if value else "RESTOCK") for key, value in current.items()
               if key in verified and type(before.get(key)) is bool and before[key] != value]
    updated = {key: before[key] for key in verified if type(before.get(key)) is bool}
    updated.update(current)
    return {"name": name, "skus": updated, "purchase_controls_v2": sorted(updated)}, changes


# ======================== 主逻辑 ========================
def check_product(url):
    try:
        info = parse_product(fetch_page_with_retry(url))
        if info["number"] != urlsplit(url).path.rsplit("/", 1)[-1] or not info["name"]:
            return url, None
        return url, info
    except Exception as e:
        logger.warning(f"抓取失败: {url} → {e}")
        return url, None

def probe_delisted(candidate):
    url = candidate["url"]
    status, final, body = fetch_evidence(url, {"User-Agent": USER_AGENT,
        "Accept-Language": "ja,en;q=0.9"})
    return evidence_kind("lizlisa", url, status, final, body)


def main():
    if "--test-notify" in sys.argv:
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】", "sku": "ピンク(110)", "number": "262-6230-0", "url": "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/262-6230-0", "time": datetime.now().isoformat()},
            {"type": "RESTOCK", "product_name": "【测试-补货】", "sku": "ブラック(104)", "number": "262-6230-0", "url": "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/262-6230-0", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试-上新】", "sku": "ホワイト(104)", "number": "262-6230-0", "url": "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/262-6230-0", "time": datetime.now().isoformat()},
            {"type": "SALE", "product_name": "【测试-折扣】", "sku": "全色", "number": "262-6230-0", "url": "https://www.tokyokawaiilife.jp/fs/lizlisaadmin/262-6230-0", "image": "", "new_price": 7245, "discount": "30%", "compare_txt": "~~¥10,350~~ →", "time": datetime.now().isoformat()},
        ])
        return

    product_urls = discover_product_urls()
    if not product_urls:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        failed_state = load_state()
        invalidate_round(failed_state, lambda st: failed_state.update(st))
        save_state(failed_state)
        flush_outbox(failed_state)
        return

    # 分批扫描：每轮只扫一部分，从上次停下的位置继续
    prev = load_state()
    all_urls = sorted(product_urls)
    cursor = prev.get("_cursor", 0)
    if cursor >= len(all_urls):
        cursor = 0
    batch = all_urls[cursor:cursor + MAX_PER_RUN]
    next_cursor = cursor + len(batch)
    if next_cursor >= len(all_urls):
        next_cursor = 0
    logger.info(f"lizlisa 监控启动: 总 {len(all_urls)} 个，本轮扫 {len(batch)} 个 (从第 {cursor} 个开始)")

    # 上新检测：维护一个独立的"已见过商品"集合（与分批游标无关）
    seen_urls = set(prev.get("_seen_urls", []))
    # 双保险：如果 _seen_urls 为空，但 prev 里有旧商品，用旧商品 URL 初始化
    if not seen_urls:
        seen_urls = {k for k in prev.keys() if not k.startswith("_")}
        if seen_urls:
            logger.info(f"从旧状态恢复 {len(seen_urls)} 个已见商品")

    # 重建检测：基于实际有 SKU 状态的商品数，而不是 _seen_urls
    products_with_skus = len([k for k in prev.keys() if not k.startswith("_")])

    confirmed = confirmed_keys(prev)
    seen_urls.update(confirmed)
    live_keys = set()
    new_state = {}
    new_prices = {}
    events = []

    # ===== 全局新品检测：立即处理，不受 cursor 影响 =====
    new_product_urls = set(all_urls) - seen_urls
    if new_product_urls:
        logger.info(f"发现 {len(new_product_urls)} 个新商品链接，立即处理")
        for url in sorted(new_product_urls)[:30]:  # 每轮最多处理30个，防限流
            try:
                _, info = check_product(url)
                if not info or not info.get("skus"):
                    continue
                cur = observed_skus(info)
                if cur:
                    live_keys.add(url)
                new_state[url], _ = merge_observations({}, cur, info["name"])
                new_prices[url] = info.get("price_info", {})
                seen_urls.add(url)
                # 上新通知
                first = info["skus"][0]
                first_sku = first["name"]
                color_images = info.get("color_images", {})
                sku_image = color_images.get(first["colour"], "") or info.get("image", "")
                events.append({"type": "NEW", "product_name": info["name"], "sku": first_sku, "number": info.get("number", ""), "url": url, "image": sku_image, "time": datetime.now().isoformat()})
                logger.info(f"🆕 上新: {info['name']}")
            except Exception as e:
                logger.warning(f"新品处理失败: {url} → {e}")

    # ===== 正常分批扫描（卖空/补货）=====
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(check_product, u): u for u in batch}
        for f in as_completed(futures):
            url, info = f.result()
            if not info:
                # 抓取失败，保留旧状态
                if url in prev:
                    new_state[url] = prev[url]
                    logger.info(f"抓取失败，保留旧状态: {url}")
                continue
            # 跳过已经在全局新品处理里加过的
            if url in new_state:
                continue
            if not info["skus"]:
                continue
            cur = observed_skus(info)
            changes = []
            if cur:
                live_keys.add(url)
                prior = prev.get(url, {})
                if url in confirmed:
                    prior = dict(prior)
                    prior["skus"] = dict(prior.get("skus", {}), **{k: True for k in cur})
                    prior["purchase_controls_v2"] = sorted(set(prior.get("purchase_controls_v2", [])) | set(cur))
                new_state[url], changes = merge_observations(prior, cur, info["name"])
            new_prices[url] = info.get("price_info", {})
            color_images = info.get("color_images", {})
            sku_colours = {sku["name"]: sku["colour"] for sku in info["skus"]}
            for sn, event_type in changes:
                sku_image = color_images.get(sku_colours.get(sn, sn), "") or info.get("image", "")
                events.append({"type": event_type, "product_name": info["name"], "sku": sn,
                               "number": info.get("number", ""), "url": url, "image": sku_image,
                               "time": datetime.now().isoformat()})
                logger.info(f"{event_type}: {info['name']} - {sn}")

            # ===== 折扣检测（商品级价格；新商品次轮起对比）=====
            if url in prev:
                pi = info.get("price_info", {})
                new_price, compare = pi.get("price", 0), pi.get("compare", 0)
                old_price = prev.get("_prices", {}).get(url, {}).get("price", 0)
                if new_price and old_price and new_price != old_price:
                    if new_price > old_price:
                        # ===== 价格回调检测（涨价 >=2% 触发）=====
                        rise = round((new_price / old_price - 1) * 100)
                        if rise >= 2:
                            sku_image = info.get("image", "")
                            events.append({"type": "PRICE_UP", "product_name": info["name"], "sku": "全色", "number": info.get("number", ""), "url": url, "image": sku_image, "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                            logger.info(f"📈 回调: {info['name']} ¥{old_price:,}→¥{new_price:,}")
                    else:
                        if compare and compare > new_price:
                            base_price, compare_txt = compare, f"~~¥{compare:,}~~ →"
                        else:
                            base_price, compare_txt = old_price, f"¥{old_price:,} →"
                        discount = round((1 - new_price / base_price) * 100)
                        if discount >= 2:
                            sku_image = info.get("image", "")
                            events.append({"type": "SALE", "product_name": info["name"], "sku": "全色", "number": info.get("number", ""), "url": url, "image": sku_image, "new_price": new_price, "discount": f"{discount}%", "compare_txt": compare_txt, "time": datetime.now().isoformat()})
                            logger.info(f"📉 折扣: {info['name']} ¥{old_price:,}→¥{new_price:,}")

    logger.info(f"本轮扫描完成: {len(new_state)} 个商品, {len(events)} 个变化")

    # merge_observations already only emits transitions backed by verified
    # historical SKU states. Do not suppress and then save them in a rebuild.
    # The durable queue is written before the ordinary email is attempted.

    # 合并旧状态：保留未扫描商品的 SKU 数据，只更新本轮扫过的
    final_state = dict(prev)
    final_state.update(new_state)
    final_state["_cursor"] = next_cursor
    final_state["_seen_urls"] = sorted(seen_urls)
    # 价格必须 merge 而不是覆盖：游标制每轮只扫一段，覆盖会把未扫段的价格记录清空，
    # 导致下轮扫到时无旧价可比、折扣检测失效
    merged_prices = dict(prev.get("_prices", {}))
    merged_prices.update(new_prices)
    final_state["_prices"] = merged_prices
    if products_with_skus and DISCOVERY_COMPLETE:
        candidates = {}
        listed = set(all_urls)
        for url, old in prev.items():
            if url.startswith("_") or url in listed or not isinstance(old, dict):
                continue
            code = urlsplit(url).path.rsplit("/", 1)[-1]
            if not re.fullmatch(r"\d+-\d+-\d+", code) or url != PRODUCT_URL_TEMPLATE.format(code):
                continue
            stocks = old.get("skus", {})
            verified = set(old.get("purchase_controls_v2", []))
            # Legacy snapshots are only candidate locators/labels, NOT proof of
            # availability. A real exact public 404 + official marker still has
            # to be observed in three separate healthy rounds by delist_guard.
            if verified:
                possible = any(stocks.get(sku) is False for sku in verified)
                historical = [sku for sku in stocks if sku in verified]
            else:
                possible = any(type(value) is bool for value in stocks.values())
                historical = [sku for sku in stocks if type(stocks[sku]) is bool]
            if not possible or not historical:
                continue
            candidates[url] = {"code": code, "name": old.get("name", code),
                               "url": url, "skus": historical}
        reconcile_delists(prev, final_state, live_keys=live_keys, candidates=candidates,
                          probe=probe_delisted, send_email=send_email,
                          brand="lizlisa", logger=logger)
    elif not DISCOVERY_COMPLETE:
        invalidate_round(final_state, lambda reset_state: final_state.update(reset_state))
    final_state["_event_outbox"] = list(prev.get("_event_outbox", [])) + events
    save_state(final_state)
    flush_outbox(final_state)
    logger.info(f"状态已保存（下一轮从第 {next_cursor} 个开始，已记录 {len(seen_urls)} 个商品）")

if __name__ == "__main__":
    main()
