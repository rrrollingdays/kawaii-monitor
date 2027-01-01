#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ROSEMUSE (Rosé Muse, 大谷映美里监制品牌; 店铺 bunnyapartment.com, WooCommerce 建站)
卖空/补货/上新/折扣监控脚本
- 走 WooCommerce Store API（wp-json/wc/store/v1/products），brand=1525 只取 Rosé Muse
- 商品自带真货号 sku（如 RM264JK1013），is_in_stock/on_sale/prices 一应俱全
- 多规格商品按官网变体 ID 监控颜色／尺码；单规格商品仍按商品监控
- 支持卖空通知 + 补货通知 + 上新通知 + 折扣/回调通知
- 邮件 + Bark 双通道通知（微信已停用）
- 首轮运行仅建立基线，不推送任何通知（避免重建刷屏）
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from buyer_headless_adapters import rose_observe
from public_buyer_chrome import PublicChrome, PublicChromeBatch, TransportLost, AccessRestricted
from buyer_page_evidence import BUYABLE, PREORDER, SOLD_OUT, UNKNOWN
from rendered_variant_guard import KEY as VARIANT_GUARD, formal_run, priorities, batch_plan, advance, mark_delivered
from html import escape

SHOP = "https://bunnyapartment.com"
PRODUCTS_API = SHOP + "/wp-json/wc/store/v1/products?per_page=100&page={page}&brand=1525"
VARIATIONS_API = SHOP + "/wp-json/wc/store/v1/products?"
VARIATION_BATCH_SIZE = 100
PRODUCT_URL_TEMPLATE = SHOP + "/product/{}"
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
REQUEST_TIMEOUT = 25
PAGE_DELAY = 2            # 翻页间隔（秒），礼貌抓取
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/rosemuse_state.json")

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

def notify_events(events):
    sent=set()
    for kind,fn in [("NEW",_notify_new),("SALE",_notify_sale),("PRICE_UP",_notify_priceup),
                    ("SOLD_OUT",_notify_soldout),("RESTOCK",_notify_restock)]:
        group=[e for e in events if e["type"]==kind]
        if group:
            try:
                if fn(group) is True:sent.add(kind)
            except Exception:logger.exception("邮件通知失败 %s",kind)
    return sent


def flush_buyer_outbox(state):
    queue=state.get("_event_outbox",[])
    if queue:
        sent=notify_events(queue)
        state["_event_outbox"]=[e for e in queue if e.get("type") not in sent]
        save_state(state)


def _event_rows(events):
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        code_html = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code_html}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    return rows

def _event_desp(events, heading):
    desp = f"### {heading}\n\n"
    for e in events:
        code_line = f"- 货号: {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**" + (f" - {e['variant_label']}" if e.get("variant_label") else "") + f"\n{code_line}- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _notify_sale(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📉 [rosemuse] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[rosemuse]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [rosemuse] {len(events)} 个商品限时折扣"
        title = f"[rosemuse]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        code_html = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code_html}</td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [rosemuse] 限时折扣</h2><p>{len(events)} 个商品降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [rosemuse] 限时折扣\n\n"
    for e in events:
        code_line = f"- 货号: {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**\n{code_line}- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（-{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_priceup(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📈 [rosemuse] 回调: {e['product_name']} +{e['discount']}"
        title = f"[rosemuse]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [rosemuse] {len(events)} 个商品价格回调"
        title = f"[rosemuse]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        code_html = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code_html}</td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [rosemuse] 价格回调</h2><p>{len(events)} 个商品涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [rosemuse] 价格回调\n\n"
    for e in events:
        code_line = f"- 货号: {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**\n{code_line}- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（+{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_soldout(events):
    unit = "个SKU" if all(e.get("variant_label") for e in events) else "条库存变动："
    if len(events) == 1:
        e = events[0]
        subject = f"🚨 [rosemuse] 卖空: {stock_subject(e)}"
        title = f"[rosemuse]卖空:{e['product_name'][:15]}" + (f" - {e['variant_label']}" if e.get('variant_label') else '')
    else:
        subject = f"🚨 [rosemuse] {len(events)} {unit}卖空"
        title = f"[rosemuse]{len(events)}个卖空"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{stock_event_name(e)}<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span></td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [rosemuse] 商品卖空告警</h2><p>{len(events)} {unit}卖空:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = _event_desp(events, "[rosemuse] 卖空告警")
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_restock(events):
    unit = "个SKU" if all(e.get("variant_label") for e in events) else "条库存变动："
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [rosemuse] 补货: {stock_subject(e)}"
        title = f"[rosemuse]补货:{e['product_name'][:15]}" + (f" - {e['variant_label']}" if e.get('variant_label') else '')
    else:
        subject = f"📦 [rosemuse] {len(events)} {unit}补货"
        title = f"[rosemuse]{len(events)}个补货"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{stock_event_name(e)}<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span></td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📦 [rosemuse] 补货通知</h2><p>{len(events)} {unit}补货:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = _event_desp(events, "[rosemuse] 补货通知")
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [rosemuse] 上新: {e['product_name']}（货号{e['code']}）"
        title = f"[rosemuse]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [rosemuse] {len(events)} 个商品上新"
        title = f"[rosemuse]{len(events)}个上新"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span></td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [rosemuse] 上新通知</h2><p>{len(events)} 个新商品上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = _event_desp(events, "[rosemuse] 上新通知")
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

# ======================== 抓取与解析 ========================
def fetch_json(url, retries=4, base_delay=5):
    """带重试的 JSON 抓取（429/5xx 退避）"""
    for attempt in range(1, retries + 1):
        try:
            req = Request(url, headers=dict(BASE_HEADERS, Accept="application/json"))
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(f"HTTP {e.code}，{delay}s 后重试 ({attempt}/{retries}): {url}")
                time.sleep(delay)
                continue
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))
                continue
            raise

def fetch_catalog_page(page):
    """WooCommerce exposes its exact total and page count in response headers."""
    url = PRODUCTS_API.format(page=page)
    for attempt in range(3):
        try:
            req = Request(url, headers=BASE_HEADERS)
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                if urlsplit(resp.geturl()).netloc != urlsplit(SHOP).netloc:
                    raise ValueError("WooCommerce catalog redirected to another host")
                return (json.loads(resp.read().decode("utf-8")),
                        int(resp.headers["X-WP-Total"]), int(resp.headers["X-WP-TotalPages"]))
        except (OSError, ValueError, TypeError, KeyError):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def discover_products():
    """Reject incomplete, repeated or changing WooCommerce pagination."""
    products, ids = [], set()
    expected = None
    for page in range(1, 31):
        batch, total, pages = fetch_catalog_page(page)
        if (not isinstance(batch, list) or total < 0 or pages < 0
                or pages != (total + 99) // 100 or pages > 30):
            raise ValueError("Rosé Muse 目录页数异常")
        expected = (total, pages) if expected is None else expected
        rows = [p.get("id") for p in batch if isinstance(p, dict)]
        if ((total, pages) != expected or len(rows) != len(batch)
                or len(rows) != min(100, max(0, total - (page - 1)*100))
                or any(type(x) is not int or x <= 0 for x in rows)
                or len(set(rows)) != len(rows) or ids.intersection(rows)):
            raise ValueError("Rosé Muse 目录分页不完整或重复")
        ids.update(rows)
        products.extend(batch)
        if page >= pages:
            if len(products) != total:
                raise ValueError("Rosé Muse 官网目录总数不一致")
            return products
        time.sleep(PAGE_DELAY)
    raise ValueError("Rosé Muse 目录超过安全分页上限")


def exact_product(pid, code):
    # The old Woo invalid-ID API could outlive/lag the real public page.
    # No validated real buyer-page absence template yet. Fail closed until
    # direct exact-route repeated explicit official absence evidence exists.
    return "UNKNOWN"


def probe_delist(candidate):
    return "UNKNOWN"


def delist_candidates(previous, present_codes, present_ids):
    groups = {}
    for pid, record in previous.items():
        if pid.startswith("_") or not isinstance(record, dict):
            continue
        code = str(record.get("sku") or "").strip().upper()
        if not code or not re.fullmatch(r"[1-9][0-9]*", pid):
            continue
        group = groups.setdefault(code, {"code": code, "name": record.get("name", code),
                                        "url": PRODUCT_URL_TEMPLATE.format(pid), "ids": [], "skus": [],
                                        "active": False})
        group["ids"].append(pid)
        variants = record.get("variants") or {}
        for variant in variants.values():
            label = variant.get("label")
            if label:
                variant_code = variant.get("sku")
                group["skus"].append(label + ("（" + variant_code + "）" if variant_code else ""))
        if not variants:
            group["skus"].append("商品货号 " + code + "（历史无独立规格记录）")
        group["active"] |= (record.get("in_stock") is True or
                            any(v.get("in_stock") is True for v in variants.values()))
        if pid in present_ids:
            present_codes.add(code)
    return {code:p for code,p in groups.items() if p["active"] and code not in present_codes}

def coming_soon(product):
    return ((product.get("add_to_cart") or {}).get("text") or "").strip().casefold() == "coming soon"


def discover_variations(products):
    """Bulk read known variations. Missing or invalid rows are unknown, not sold out."""
    owners = {}
    for product in products:
        if product.get("type") != "variable" or coming_soon(product):
            continue
        for item in product.get("variations") or []:
            vid = item.get("id")
            if type(vid) is int and vid > 0:
                owners[vid] = product["id"]

    ids = sorted(owners)
    stock = {}
    for offset in range(0, len(ids), VARIATION_BATCH_SIZE):
        batch = ids[offset:offset + VARIATION_BATCH_SIZE]
        wanted = set(batch)
        try:
            rows = fetch_json(VARIATIONS_API + urlencode({
                "type": "variation",
                "include": ",".join(map(str, batch)),
                "per_page": len(batch),
                "_fields": "id,parent,type,sku,variation,is_in_stock,is_purchasable",
            }), retries=2, base_delay=3)
            if not isinstance(rows, list):
                raise ValueError("变体接口未返回列表")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                vid = row.get("id")
                if (type(vid) is not int or vid not in wanted or
                        row.get("parent") != owners[vid] or row.get("type") != "variation"):
                    continue
                available = row.get("is_in_stock")
                purchasable = row.get("is_purchasable")
                label = row.get("variation")
                if type(available) is not bool or not isinstance(label, str) or not label.strip():
                    continue
                # In-stock but website reports not purchasable: don't infer sold out
                # or send a false restock. An explicit out-of-stock flag is conclusive.
                if available and purchasable is not True:
                    continue
                stock[str(vid)] = {"in_stock": available, "label": label.strip(),
                                   "sku": (row.get("sku") or "").strip()}
        except (OSError, ValueError) as exc:
            logger.warning("变体批次 %d 未读到，保留旧状态: %s", offset // VARIATION_BATCH_SIZE + 1, exc)
        if offset + VARIATION_BATCH_SIZE < len(ids):
            time.sleep(PAGE_DELAY)
    logger.info("本轮确认 %d/%d 个官网规格", len(stock), len(ids))
    return stock


def variant_event(product, code, url, current, previous):
    old_stock = previous.get("in_stock") if isinstance(previous, dict) else None
    if type(old_stock) is not bool or old_stock == current["in_stock"]:
        return None
    label = re.sub(r"(?:^|(?<=, ))(?:色|サイズ)\s*[:：]\s*", "", current["label"])
    label = label.replace(", ", " / ")
    return {"type": "RESTOCK" if current["in_stock"] else "SOLD_OUT",
            "product_name": product["name"], "code": code, "variant_label": label,
            "variant_code": current["sku"], "url": url, "image": product["image"],
            "time": datetime.now().isoformat()}


def stock_subject(event):
    name = f"{event['product_name']}（货号{event['code']}）"
    return name + (" - " + event["variant_label"] if event.get("variant_label") else "")


def stock_event_name(event):
    name = escape(event["product_name"])
    if event.get("variant_label"):
        name += " - " + escape(event["variant_label"])
        if event.get("variant_code"):
            name += "<br>规格货号: " + escape(event["variant_code"])
    return name


def _to_int(v):
    try:
        return int(float(v or 0))
    except (ValueError, TypeError):
        return 0

def parse_product(p):
    """把 WooCommerce 商品 JSON 规整为监控内部结构"""
    prices = p.get("prices") or {}
    price = _to_int(prices.get("price"))
    regular = _to_int(prices.get("regular_price"))
    sale = _to_int(prices.get("sale_price"))
    # 折扣基准价：有 compare（原价高于现价）用原价，否则用上轮价判断
    compare = regular if regular > price else 0
    images = p.get("images") or []
    image = images[0].get("src", "") if images else ""
    return {
        "name": p.get("name", ""),
        "sku": (p.get("sku") or "").strip(),
        "in_stock": None,  # catalog metadata must never infer buyer stock
        "on_sale": bool(p.get("on_sale", False)),
        "price": price,
        "compare": compare,
        "image": image,
    }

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
    tmp=STATE_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(state,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(tmp,STATE_FILE)


def scoped_buyer_observations(raw_products, previous, cursor, priority=()):
    # Preserve original full brand catalogue and historical inventory scope.
    # Woo metadata only discovers public routes; never use its availability.
    routes={}
    for pid,old in previous.items():
        if pid.startswith("_") or not isinstance(old,dict):continue
        code=str(old.get("sku") or "").strip()
        if code and (old.get("in_stock") is True or any(v.get("in_stock") is True for v in (old.get("variants") or {}).values())):
            routes[pid]=code
    for item in raw_products:
        code=str(item.get("sku") or "").strip();pid=str(item.get("id") or "")
        if code and re.fullmatch(r"[1-9][0-9]*",pid):
            routes[pid]=code
    ordered=sorted(routes,key=lambda p:int(p))
    if not ordered:return {},0,False
    start=int(cursor)%len(ordered)
    # One isolated browser; rotating coverage rather than hammering the entire
    # brand at once. Unknown/out-of-batch SKUs retain their previous state.
    limit=max(1,min(150,int(os.environ.get("ROSE_BUYER_BATCH","100"))))
    batch=batch_plan(ordered,start,limit,priority)
    actual={};restricted=False;processed=0
    try:
        with PublicChromeBatch(PublicChrome) as ch:
            for pid,advance_cursor in batch:
                code=routes[pid]
                try:
                    obs=ch.observe(rose_observe,code,pid)
                    if obs.get("rows"):actual[pid]=obs
                except AccessRestricted:
                    restricted=True;logger.warning("Rosé官网访问限制，暂停实际买家库存读取");break
                except TransportLost:
                    restricted=True;logger.warning("Rosé本地浏览器传输中断，停止本批");break
                except Exception as exc:logger.warning("Rosé实际商品页未知 %s: %s",code,exc)
                processed=max(processed,advance_cursor)
                time.sleep(.8)
    except Exception as exc:
        restricted=True;logger.warning("Rosé实际买家浏览器无法继续，保留旧库存: %s",exc)
    logger.info("Rosé实际公开购买页范围=%s，本批=%s，已核=%s",len(ordered),len(batch),len(actual))
    return actual,(start+processed)%len(ordered),restricted


def merge_actual_variants(old, observation, product_code):
    old_variants=old.get("variants") or {}
    if observation.get("simple"):
        whole=observation.get("whole")
        stock=whole in (BUYABLE,PREORDER) if whole in (BUYABLE,PREORDER,SOLD_OUT) else old.get("in_stock")
        return dict(old_variants),stock,[]
    variants=dict(old_variants)
    changes=[]
    obs_code=observation.get("code","")
    base_scope=obs_code.upper()==product_code.upper()
    for row in observation.get("rows",[]):
        if len(row)<5:continue
        colour,size,status,_why,sku=row[:5]
        vid=str(row[5]) if len(row)>5 else ""
        if status not in (BUYABLE,PREORDER,SOLD_OUT):continue
        if not base_scope and (not sku or sku.upper()!=obs_code.upper()):
            continue
        # A selected variant's actual visible sku and variation ID are preferred.
        # Otherwise require an exact uniquely matched historical label; no guesses.
        matches=[k for k,v in old_variants.items() if sku and v.get("sku")==sku]
        if not matches and colour:
            target="色: "+colour+(", サイズ: "+size if size else "")
            matches=[k for k,v in old_variants.items() if v.get("label")==target]
        if len(matches)==1:vid=matches[0]
        elif len(matches)>1:continue
        elif not re.fullmatch(r"[1-9][0-9]*",vid) or not sku:continue
        if not base_scope and vid not in old_variants:continue
        label="色: "+colour+(", サイズ: "+size if size else "")
        current={"in_stock":status in (BUYABLE,PREORDER),"label":label,"sku":sku or old_variants.get(vid,{}).get("sku","")}
        before=old_variants.get(vid)
        if isinstance(before,dict) and type(before.get("in_stock")) is bool and before["in_stock"] != current["in_stock"]:
            changes.append((current,before))
        variants[vid]=current
    stock=old.get("in_stock")
    if base_scope:
        whole=observation.get("whole")
        if whole in (BUYABLE,PREORDER,SOLD_OUT):
            unresolved=any(v.get("in_stock") is True for v in variants.values())
            if whole!=SOLD_OUT or not unresolved:stock=whole in (BUYABLE,PREORDER)
    return variants,stock,changes


def main():
    if "--test-notify" in sys.argv and "--dry-run" not in sys.argv:
        url = PRODUCT_URL_TEMPLATE.format("353704")
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】", "code": "RM264JK1013", "url": url, "image": "", "time": datetime.now().isoformat()},
            {"type": "RESTOCK", "product_name": "【测试-补货】", "code": "RM264KT1115", "url": url, "image": "", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试-上新】", "code": "RM264OP1139", "url": url, "image": "", "time": datetime.now().isoformat()},
            {"type": "SALE", "product_name": "【测试-折扣】", "code": "RM264OP1140", "url": url, "image": "", "new_price": 11550, "discount": "30%", "compare_txt": "~~¥16,500~~ →", "time": datetime.now().isoformat()},
        ])
        return

    try:
        raw_products = discover_products()
    except Exception as exc:
        logger.warning("日本官网目录读取失败，本轮保留旧状态：%s", exc)
        if "--dry-run" not in sys.argv:
            invalidate_round(load_state(), save_state)
        return
    if not raw_products:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        if "--dry-run" not in sys.argv:
            invalidate_round(load_state(), save_state)
        return

    prev = load_state()
    seen = set(prev.get("_seen", []))
    # 双保险：_seen 为空但已有商品状态，从旧状态恢复
    product_states = {k: v for k, v in prev.items() if not k.startswith("_")}
    if not seen and product_states:
        seen = set(product_states.keys())
        logger.info(f"从旧状态恢复 {len(seen)} 个已见商品")

    # 首轮运行（无任何历史状态）：只建基线，不推送任何通知
    is_baseline = not product_states

    start_cursor=prev.get("_buyer_cursor",0)
    if not prev.get("_buyer_transport_v2"):start_cursor=max(0,int(start_cursor)-max(1,min(150,int(os.environ.get("ROSE_BUYER_BATCH","100")))))
    run_no=formal_run(os.environ)
    guard_previous=prev.get(VARIANT_GUARD,{})
    priority=priorities(guard_previous,run_no,max(1,min(150,int(os.environ.get('ROSE_BUYER_BATCH','100')))))
    buyer_actual,buyer_cursor,buyer_restricted=scoped_buyer_observations(raw_products,product_states,start_cursor,priority)
    current = {}
    events = []
    old_delisted = confirmed_keys(prev)
    live_codes = set()
    present_codes = {str(p.get("sku") or "").strip().upper() for p in raw_products if p.get("sku")}
    present_ids = {str(p.get("id")) for p in raw_products}

    for p in raw_products:
        pid = str(p.get("id", "")).strip()
        if not pid:
            continue
        url = PRODUCT_URL_TEMPLATE.format(pid)
        info = parse_product(p)
        code = info["sku"] or pid
        style_code = info["sku"].strip().upper()
        obs=buyer_actual.get(pid,{})
        if style_code and obs.get("rows"):
            live_codes.add(style_code)
        recovering = style_code in old_delisted
        current[pid] = info

        prev_info = prev.get(pid, {})
        info["in_stock"]=prev_info.get("in_stock")
        info["variants"]=dict(prev_info.get("variants") or {})

        # —— 上新检测 ——
        if pid not in seen:
            seen.add(pid)
            if not is_baseline and not recovering:
                events.append({"type": "NEW", "product_name": info["name"], "code": code, "url": url, "image": info["image"], "time": datetime.now().isoformat()})
                logger.info(f"🆕 上新: {info['name']}")

        # Actual selected variant controls are the only stock evidence.
        # UNKNOWN never overwrites old stock or creates a notification.
        if obs.get("rows"):
            variants,whole,changes=merge_actual_variants(prev_info,obs,code)
            info["variants"]=variants
            info["in_stock"]=whole
            if not is_baseline:
                for variant,before in changes:
                    event=variant_event(info,code,url,variant,before)
                    if event:events.append(event)
                before=prev_info.get("in_stock")
                if not variants and type(before) is bool and type(whole) is bool and before!=whole:
                    events.append({"type":"RESTOCK" if whole else "SOLD_OUT","product_name":info["name"],
                                   "code":code,"url":url,"image":info["image"],"time":datetime.now().isoformat()})

        # —— 折扣/回调检测（对比上轮价格）——
        if not is_baseline and prev_info.get("price"):
            old_price = prev_info["price"]
            new_price = info["price"]
            if new_price and new_price != old_price:
                if new_price > old_price:
                    rise = round((new_price / old_price - 1) * 100)
                    if rise >= 2:
                        events.append({"type": "PRICE_UP", "product_name": info["name"], "code": code, "url": url, "image": info["image"], "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                        logger.info(f"📈 回调: {info['name']} ¥{old_price:,}→¥{new_price:,}")
                else:
                    if info["compare"] and info["compare"] > new_price:
                        base_price, compare_txt = info["compare"], f"~~¥{info['compare']:,}~~ →"
                    else:
                        base_price, compare_txt = old_price, f"¥{old_price:,} →"
                    discount = round((1 - new_price / base_price) * 100)
                    if discount >= 2:
                        events.append({"type": "SALE", "product_name": info["name"], "code": code, "url": url, "image": info["image"], "new_price": new_price, "discount": f"{discount}%", "compare_txt": compare_txt, "time": datetime.now().isoformat()})
                        logger.info(f"📉 折扣: {info['name']} ¥{old_price:,}→¥{new_price:,}")

    # A historical exact buyer page may remain live even when absent from the API catalog.
    # The actual page wins for that route; preserve old metadata.
    for pid,obs in buyer_actual.items():
        if pid in current or pid not in product_states:continue
        old=product_states[pid]
        code=str(old.get("sku") or pid)
        variants,whole,changes=merge_actual_variants(old,obs,code)
        current[pid]={**old,"variants":variants,"in_stock":whole}
        live_codes.add(code.upper())
        if not is_baseline:
            for variant,before in changes:
                event=variant_event(current[pid],code,PRODUCT_URL_TEMPLATE.format(pid),variant,before)
                if event:events.append(event)

    logger.info(f"本轮扫描完成: {len(current)} 个商品, {len(events)} 个变化")

    # 抓取失败兜底：本轮没看到的商品保留旧状态（避免接口抖动导致状态丢失）
    final_state = {k: v for k, v in prev.items() if k.startswith("_")}
    for pid, info in current.items():
        final_state[pid] = info
    for pid, old in prev.items():
        if not pid.startswith("_") and pid not in current and isinstance(old, dict) and "in_stock" in old:
            final_state[pid] = old
            logger.info(f"本轮未扫到，保留旧状态: {old.get('name', pid)}")
    final_state["_seen"] = sorted(seen)
    final_state["_buyer_cursor"] = buyer_cursor
    final_state["_buyer_transport_v2"] = True
    owners={pid:str(o.get("sku") or "").strip().upper() for pid,o in product_states.items()}
    owners.update({str(p.get("id")):str(p.get("sku") or "").strip().upper() for p in raw_products})
    from collections import Counter
    owner_count=Counter(owners.values())
    unique={pid for pid in present_ids if owners.get(pid) and owner_count[owners[pid]]==1}
    scopes={pid:{**obs.get("variant_scope",{}),"owner":owners.get(pid)}
            for pid,obs in buyer_actual.items() if pid in unique}
    history,removed=advance(guard_previous,scopes,run_no,healthy=not buyer_restricted,unique_routes=unique,run_id=os.environ.get('GITHUB_RUN_ID'))
    final_state[VARIANT_GUARD]=history
    if "--dry-run" in sys.argv:
        for event in events:
            logger.info("DRY RUN %s: %s", event["type"], stock_subject(event))
        logger.info("演练模式：未发通知、未写状态")
        return
    # Whole-item absence is UNKNOWN until its actual public branded error page
    # is verified. Never accept a Woo API invalid-id as buyer-page delisting.
    if buyer_restricted:
        invalidate_round(final_state,lambda st:final_state.update(st))
    else:
        reconcile_delists(prev,final_state,live_keys=live_codes,candidates={},probe=probe_delist,
                          send_email=send_email,brand="rosemuse",logger=logger,max_probes=0)
    final_state["_event_outbox"]=list(prev.get("_event_outbox",[]))+events
    save_state(final_state)
    if not is_baseline:
        flush_buyer_outbox(final_state)
        fresh=[]
        for pid,label,identity in removed:
            item=final_state.get(pid,{})
            vid,sep,sku=identity.partition("|")
            old=item.get("variants",{}).get(vid)
            if not sep or not old or old.get("sku")!=sku or old.get("label")!=label:continue
            if old.get("in_stock") is False:
                mark_delivered(history,pid,label,identity,run_no);continue
            if old.get("in_stock") is not True:continue
            event=variant_event(item,owners[pid],PRODUCT_URL_TEMPLATE.format(pid),{**old,"in_stock":False},old)
            if event:fresh.append((pid,label,identity,vid,event))
        # A failed removal alert is never retried blindly; the same exact absence
        # must be freshly proven on a subsequent consecutive formal round.
        if fresh and "SOLD_OUT" in notify_events([row[4] for row in fresh]):
            for pid,label,identity,vid,event in fresh:
                if mark_delivered(history,pid,label,identity,run_no):
                    final_state[pid]["variants"][vid]["in_stock"]=False
        if removed:save_state(final_state)
    logger.info(f"状态已保存（共 {len(final_state) - 1} 个商品，已见 {len(seen)} 个）")

if __name__ == "__main__":
    main()

