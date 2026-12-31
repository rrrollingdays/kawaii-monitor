#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
palcloset.jp / OLIVE des OLIVE 卖空/补货/上新监控脚本 v2
- v1 用列表页 SKU 集合做"出现/消失"检测 → 误报严重：
  Palcloset 列表页不反映库存状态（全卖空商品仍挂在列表），
  且列表有 CDN 显示抖动（同一 SKU 时隐时现）→ 卖空/补货交替误报
- v2 改为详情页真相源：
  * 列表页（4页）只用于发现商品 ID 集合 + 新商品
  * 每个商品的详情页是服务端渲染的稳定数据：颜色×尺码×在庫あり/在庫なし
  * 每轮全量体检（约 153 商品 = 157 请求），状态翻转才发通知
- 防抖动三重保险：
  * 只有连续三轮日本官网明确不展示才认定待复核下架，普通失败保留旧状态
  * 一轮内详情页失败率 >30% → 本轮作废（数据不可信）
  * 通知只在 OK↔OUT 真实翻转时发，列表抖动不再产生事件
- 邮件(多收件人) + 微信 + Bark(带图) 三通道通知
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime, timezone
from html import unescape
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit
from pal_buyer_evidence import read_buyer_page, merge_history, reset_round, ScanBlocked, close_browser, fetch_public_html, parse_catalog_cards, scan_round_id, reconcile_variant_absence, ambiguous_variant_identity, clear_variant_absence, VARIANT_ABSENCE_KEY, variant_absence_note
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round

# curl_cffi（TLS 指纹伪装）：GitHub Actions 数据中心 IP 被 Palcloset 按 IP+TLS 指纹
# 降级渲染——返回 title 正常但无 SKU 区块的页面版本（失败率曾达 62-64%）。
# 用 impersonate="chrome124" 模拟真 Chrome 的 TLS/JA3 指纹可恢复完整页面。
try:
    from curl_cffi import requests as _creq
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False

# ======================== 配置 ========================
BASE_URL = "https://www.palcloset.jp"
BRAND = "olivedesolive"
LIST_URL = f"{BASE_URL}/display/display/?mode=zSearch&SearchItem.SORT_KEY=RELEASE_DM&b={BRAND}"
MAX_PAGES = 8            # 列表页最多翻 8 页（当前 4 页够用）
REQUEST_TIMEOUT = 25
LIST_PAGE_DELAY = 3      # 列表页翻页间隔
ITEM_DELAY = 1.2         # 详情页请求间隔（0.4s 会触发网站限流，返回拦截页导致解析为空）
MAX_ITEM_FAILURE_RATE = 0.30   # 一轮内详情页失败率超 30% → 本轮作废
DELIST_PROBE_LIMIT = 12  # 每轮追加最多12个历史可能可购的缺失货号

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
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/olive_monitor_state.json")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("olive-monitor")

# ======================== 网络请求 ========================
def explicit_unavailable(html):
    """PAL 日本商品页的明确不展示提示；不从 JS 模板或空 SKU 推断。"""
    visible = re.sub(r'<(?:script|style)\b[^>]*>.*?</(?:script|style)>|<!--.*?-->', '', html, flags=re.I | re.S)
    visible = unescape(re.sub(r'<[^>]+>', '', visible))
    visible = re.sub(r'\s+', '', visible)
    return "この商品は売り切れなどの理由により表示しておりません。" in visible

def same_japan_item(requested, final):
    a, b = urlsplit(requested), urlsplit(final)
    return (a.scheme == b.scheme == "https" and a.hostname == b.hostname == "www.palcloset.jp"
            and a.path.startswith("/display/item/") and a.path == b.path)

def fetch_url(url):
    # Normal public official HTML only; no impersonation, stock API or alternate on challenge.
    return fetch_public_html(url, REQUEST_TIMEOUT)

def fetch_url_with_retry(url, retries=3, base_delay=2):
    for attempt in range(1, retries + 1):
        try:
            return fetch_url(url)
        except ScanBlocked:
            raise
        except HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(f"{e.code} 限流，{delay}s 后重试 ({attempt}/{retries})")
                time.sleep(delay)
                continue
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))
                continue
            raise

# ======================== 列表页：发现商品 ========================
def parse_list_page(html):
    """解析一页列表 HTML，返回商品列表（goods_id + 名称 + 图）"""
    goods = {}
    for m in re.finditer(r'href="/display/item/([^/?"]+)/\?cl=(\d+)', html):
        gid = m.group(1)
        end = html.find("</a>", m.start())
        block = html[m.start():end if end > 0 else m.start() + 6000]
        dl = re.search(r"&#39;items&#39;: \[(\{.*?\})\]", block)
        if not dl:
            continue
        raw = dl.group(1).replace("&#39;", "'")
        pairs = dict(re.findall(r"'(\w+)':'([^']*)'", raw))
        name = pairs.get("item_name", "")
        if not name:
            continue
        img = ""
        im = re.search(r'data-src="([^"]+)"', block)
        if im:
            img = im.group(1).replace("&amp;", "&")
        goods.setdefault(gid, {"name": name, "image": img, "url": f"{BASE_URL}/display/item/{gid}/?b={BRAND}"})
    return list(goods.values())

class CatalogRows(dict):
    variant_catalog_complete=False

class CatalogIncomplete(ValueError):
    """Catalog shape/coverage is incomplete; access errors remain separate."""


def fetch_list_goods():
    def read_catalog(url, max_pages, require_total=True):
        out=CatalogRows(); cards=0; first_total=None; expected_last=None
        for page in range(1,max_pages+1):
            source=fetch_url_with_retry(f"{url}&p={page}")
            try:
                goods, n, total, last=parse_catalog_cards(source,page,"OLIVE des OLIVE")
            except ValueError as e:
                raise CatalogIncomplete(str(e)) from e
            if require_total and total is None:
                raise CatalogIncomplete("目录总数缺失")
            if page==1:
                first_total=total
                expected_last=last
            elif total!=first_total or last!=expected_last:
                raise CatalogIncomplete("目录分页/总数发生波动")
            cards+=n
            for gid,info in goods.items():
                out.setdefault(gid,{**info,"url":f"{BASE_URL}/display/item/{gid}/?b={BRAND}"})
            if page==last:
                if first_total is not None and cards!=first_total:
                    raise CatalogIncomplete("目录卡片数量不完整")
                out.variant_catalog_complete=first_total is not None and cards==first_total
                return out
            time.sleep(LIST_PAGE_DELAY)
        raise CatalogIncomplete("目录分页上限，不采用残缺结果")
    out=read_catalog(LIST_URL,MAX_PAGES)
    # Doll mim uses a distinct official section within PAL's underlying OLIVE seller code.
    doll=read_catalog(f"{BASE_URL}/display/display/?mode=zSearch&section_cd=dollmim1st&stock=0&g=1&type=01",MAX_PAGES,require_total=False)
    for gid,info in doll.items():
        out.setdefault(gid,info)
    out.variant_catalog_complete=out.variant_catalog_complete and doll.variant_catalog_complete
    return out

# ======================== 详情页：库存真相 ========================
def parse_item_page(html):
    """仅保留旧版解析供诊断；生产库存判断绝不调用此函数。

    解析商品详情页，返回 {sku_cd: {"variant":颜色, "size":尺码, "state":"OK"/"OUT"}}
    结构：每个颜色一个 cart_pic__desc__color 标记，其后每个尺码一个 <dl id="skuEvent">
    dt 文本形态："FREE/在庫あり"、"M/在庫なし"、可附 deliveryplan（预约出荷）
    """
    colors = [(m.start(), m.group(1)) for m in re.finditer(r'cart_pic__desc__color">カラー：([^<]+)</p>', html)]
    # 2024 改版：真实 SKU dl 从 <dl class="clearfix f_wrap" id="skuEvent"> 变为
    # <dl class="cart_inbox clearfix f_wrap">（库存文本也从 "FREE/在庫あり" 变 "FREE/<span>在庫あり</span>"，
    # 但子串判断和 size 提取逻辑不变）。打折商品还会追加 targetCoupon class（50%OFF 等），
    # 所以 class 必须宽松匹配"包含 clearfix f_wrap"而不是前缀匹配。
    dls = [(m.start(), m.group(0)) for m in re.finditer(r'<dl class="[^"]*clearfix f_wrap[^"]*"[^>]*>.*?</dl>', html, re.S)]
    if not dls:
        return {}, 0
    skus = {}
    cur_color = ""
    ci = 0
    for pos, dl in dls:
        while ci < len(colors) and colors[ci][0] < pos:
            cur_color = colors[ci][1]
            ci += 1
        dt_m = re.search(r'<dt>(.*?)</dt>', dl, re.S)
        if not dt_m:
            continue
        dt_text = re.sub(r"\s+", " ", dt_m.group(1)).strip()
        sku_m = re.search(r'name="shopSkuCd" value="(\d+)"', dl)
        if not sku_m:
            # 无有效 SKU 编号 = JS 模板块（display:none 的克隆源），跳过
            continue
        size = dt_text.split("/")[0].strip() if "/" in dt_text else ""
        stock_hint = unescape(re.sub(r"<[^>]+>", "", dt_text.split("/", 1)[-1]))
        # 用户库存规则：仅当前规格的店舗お取寄せ按缺货；其他线上可订/预售逻辑不变。
        # 即使该规格有购物车也按 OUT；不要依据全页调货说明或其他颜色判断。
        store_order = re.sub(r"\s+", "", stock_hint).startswith(("店舗お取寄せ", "店舗お取り寄せ"))
        state = "OUT" if "在庫なし" in dt_text or store_order else "OK"
        skus[sku_m.group(1)] = {
            "variant": cur_color, "size": size, "state": state, "stock_hint": stock_hint,
        }
    # 商品级价格（税抜，服务端渲染的隐藏字段，打折时同步变化）
    goods_price = 0
    pm = re.search(r'name="parteGoodsSalePrice"\s+value="(\d+)"', html)
    if pm:
        goods_price = int(pm.group(1))
    return skus, goods_price

def fetch_item_state(gid):
    skus, price, status = read_buyer_page(f"{BASE_URL}/display/item/{gid}/?b={BRAND}", gid)
    if status == "LIVE":
        return skus, price, True
    if status == "DELISTED":
        return None, 0, "DELISTED"
    return None, 0, False

# ======================== 通知 ========================
def send_email(subject, body_html):
    recipients = resolve_recipients()
    if not SMTP_USER or not SMTP_PASSWORD or not recipients:
        logger.warning("邮件配置不完整，跳过")
        return False
    msg = MIMEMultipart("alternative")
    msg["From"] = SMTP_USER
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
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
        logger.warning("Server酱未配置，跳过")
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
    m = re.search(r'src="([^"]+)"', desp)
    image_url = m.group(1) if m else ""
    text = re.sub(r"<[^>]+>", "", desp)
    text = text.replace("**", "").replace("### ", "")[:900]
    payload = {"title": title[:60], "body": text, "group": "kawaii-monitor", "level": "timeSensitive"}
    if image_url:
        payload["image"] = image_url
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

def _event_rows(events, color):
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:{color};font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    return rows

def _event_desp(events):
    desp = ""
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _notify_sale(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📉 [olive] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[olive]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [olive] {len(events)} 个商品限时折扣"
        title = f"[olive]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [OLIVE des OLIVE] 限时折扣</h2><p>{len(events)} 个商品降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [olive] 限时折扣\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（-{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_priceup(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📈 [olive] 回调: {e['product_name']} +{e['discount']}"
        title = f"[olive]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [olive] {len(events)} 个商品价格回调"
        title = f"[olive]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [OLIVE des OLIVE] 价格回调</h2><p>{len(events)} 个商品涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [olive] 价格回调\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（+{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_soldout(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🚨 [olive] 卖空: {e['product_name']} - {e['sku']}"
        title = f"[olive]卖空:{e['product_name'][:15]}"
    else:
        subject = f"🚨 [olive] {len(events)} 个SKU卖空"
        title = f"[olive]{len(events)}个SKU卖空"
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [OLIVE des OLIVE] 商品卖空</h2><p>{len(events)} 个SKU卖空:</p><table style="border-collapse:collapse;">{_event_rows(events, "#e74c3c")}</table>{variant_absence_note(events)}</body></html>'
    desp = "### [olive] 卖空\n\n" + _event_desp(events)+variant_absence_note(events,html_format=False)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_restock(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [olive] 补货: {e['product_name']} - {e['sku']}"
        title = f"[olive]补货:{e['product_name'][:15]}"
    else:
        subject = f"📦 [olive] {len(events)} 个SKU补货"
        title = f"[olive]{len(events)}个SKU补货"
    body = f'<html><body><h2 style="color:#27ae60;">📦 [OLIVE des OLIVE] 补货通知</h2><p>{len(events)} 个SKU补货:</p><table style="border-collapse:collapse;">{_event_rows(events, "#27ae60")}</table></body></html>'
    desp = "### [olive] 补货通知\n\n" + _event_desp(events)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [olive] 上新: {e['product_name']} - {e['sku']}"
        title = f"[olive]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [olive] {len(events)} 个SKU上新"
        title = f"[olive]{len(events)}个上新"
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [OLIVE des OLIVE] 上新通知</h2><p>{len(events)} 个SKU上新:</p><table style="border-collapse:collapse;">{_event_rows(events, "#e67e22")}</table></body></html>'
    desp = "### [olive] 上新通知\n\n" + _event_desp(events)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_open(events):
    subject = f"🔔 [olive] {len(events)} 个SKU正式开售"
    body = f'<html><body><h2>{subject}</h2><table>{_event_rows(events, "#27ae60")}</table></body></html>'
    return send_email(subject, body)

def notify_events(events):
    pending=[]
    for kind, notify in (("NEW", _notify_new), ("SALE", _notify_sale),
                         ("PRICE_UP", _notify_priceup), ("SOLD_OUT", _notify_soldout),
                         ("RESTOCK", _notify_restock), ("OPEN", _notify_open)):
        batch=[e for e in events if e["type"]==kind]
        if batch and not notify(batch):
            pending.extend(batch)
    return pending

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
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    except:
        pass

# ======================== 主逻辑 ========================
def invalidate_all_rounds(prev, save_state):
    cleaned=clear_variant_absence(prev)
    if not invalidate_round(cleaned,save_state) and cleaned != prev:
        save_state(cleaned)

def main():
    if "--test-notify" in sys.argv:
        notify_events([
            {"type": "RESTOCK", "product_name": "【测试】Aimerianejoieキルティングキャリーオントート", "sku": "ミント / FREE", "number": "1051200120", "url": "https://www.palcloset.jp/display/item/1051200120/", "image": "https://contents.palcloset.jp/static/images/item/652890_3064210_1.jpg", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试】ナポレオンジップブルゾン", "sku": "サックスブルー / FREE", "number": "1062060200", "url": "https://www.palcloset.jp/display/item/1062060200/", "image": "https://contents.palcloset.jp/static/images/item/746200_3068991_1.jpg", "time": datetime.now().isoformat()},
        ])
        return

    # ===== 第 1 步：发现目录。目录不完整不能推断新货号/整款下架；旧SKU购买页是独立证据。 =====
    prev = load_state()
    catalog_complete = True
    try:
        list_goods = fetch_list_goods()
        if len(list_goods) < 10:
            raise CatalogIncomplete(f"目录仅 {len(list_goods)} 商品")
    except ScanBlocked as e:
        logger.warning("官网访问受阻，本轮停止，保留旧状态")
        invalidate_all_rounds(prev, save_state)
        return
    except CatalogIncomplete as e:
        catalog_complete = False
        list_goods = {}
        if not prev.get("_goods"):
            logger.warning(f"初始目录无完整证据: {e}，无法建立基线")
            invalidate_all_rounds(prev, save_state)
            return
        logger.warning(f"目录安全闸未通过: {e}；只核对已知历史SKU，禁止本轮新增及下架推断")
    except Exception as e:
        logger.warning(f"官方目录请求失败: {e}，本轮作废，保留旧状态")
        invalidate_all_rounds(prev, save_state)
        return

    prev_goods = prev.get("_goods", {})           # {gid: {"name","image","url","skus":{}}}
    seen_goods = set(prev.get("_seen_goods", list(prev_goods.keys())))
    # Legacy _fail_count mixed network/parse errors; never migrate as evidence.
    tombstones = confirmed_keys(prev)
    prior_records = prev.get("_delist", {}).get("records", {})
    def historical_candidate(gid, old):
        historical_skus = old.get("skus", {})
        if not historical_skus:
            return None
        labels = [f"{v.get('variant','')} / {v.get('size','')} [SKU {sid}]".strip(" /")
                  for sid, v in historical_skus.items()]
        return {"code": gid, "name": old.get("name", gid),
                "url": f"{BASE_URL}/display/item/{gid}/", "skus": labels}
    candidates = {gid: candidate for gid, old in prev_goods.items()
                  if (candidate := historical_candidate(gid, old))}
    missing = [gid for gid in candidates if gid not in list_goods
               and (gid not in tombstones or prior_records.get(gid, {}).get("pending"))]
    missing.sort(key=lambda gid: (0 if prior_records.get(gid, {}).get("pending")
                                  else 1 if prior_records.get(gid, {}).get("streak") else 2,
                                  prior_records.get(gid, {}).get("last_round", 0), gid))
    # Current catalog still fully monitored; bounded additional historical candidates.
    targets = (sorted(set(list_goods) | set(seen_goods) | set(prev_goods))
               if catalog_complete else sorted(prev_goods))
    first_run = len(prev_goods) == 0
    logger.info(f"{'首次运行' if first_run else 'olive v2 启动'}: 本轮体检 {len(targets)} 个商品 (列表发现 {len(list_goods)})")

    events = []
    variant_round = scan_round_id()
    variant_counts = {}
    prior_variants = prev.get(VARIANT_ABSENCE_KEY, {})
    new_goods_state = dict(prev_goods)
    new_prices = dict(prev.get("_prices", {}))
    observed = {}
    transient = 0
    failed = 0
    consec_fail = 0   # 连续失败计数（限流退避用）

    for gid in targets:
        info = list_goods.get(gid) or prev_goods.get(gid, {})
        try:
            skus, goods_price, ok = fetch_item_state(gid)
        except ScanBlocked:
            invalidate_all_rounds(prev, save_state)
            logger.warning("真实购买页验证受阻，停止本轮；不发通知、不改库存")
            return
        if ok is True and ambiguous_variant_identity(prev_goods.get(gid, {}).get("skus", {}), skus):
            ok = "UNKNOWN"
            logger.warning("规格身份疑似替换，本轮保留: %s", gid)
        if ok is not True:
            observed[gid] = "DELISTED" if catalog_complete and ok == "DELISTED" and gid not in list_goods else "UNKNOWN"
            failed += 1
            if observed[gid] != "DELISTED":
                transient += 1
                consec_fail += 1
                if consec_fail >= 3:
                    logger.warning("连续详情读取失败，冷却45秒；不作为下架证据")
                    time.sleep(45)
                    consec_fail = 0
            time.sleep(ITEM_DELAY)
            continue

        if not catalog_complete:
            # New SKU identity must wait for a complete discovery round; do not
            # silently fold it into the previous baseline or emit a NEW email.
            historical = prev_goods[gid].get("skus", {})
            skus = {sid: row for sid, row in skus.items() if sid in historical}
            if not skus:
                observed[gid] = "UNKNOWN"
                failed += 1
                transient += 1
                time.sleep(ITEM_DELAY)
                continue
        consec_fail = 0
        observed[gid] = "LIVE"
        if goods_price:
            new_prices[gid] = goods_price
        name = info.get("name", "")
        image = info.get("image", "")
        url = info.get("url", f"{BASE_URL}/display/item/{gid}/")

        if first_run:
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": skus}
        elif gid not in prev_goods:
            # ===== 新商品 =====
            first_sku = next(iter(skus.values()), {})
            sku_label = f"{first_sku.get('variant','')} / {first_sku.get('size','')}".strip(" /")
            events.append({"type": "NEW", "product_name": name, "sku": sku_label,
                           "number": gid, "url": url, "image": image,
                           "time": datetime.now().isoformat()})
            logger.info(f"🆕 上新: {name} ({len(skus)} SKU)")
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": skus}
        else:
            # ===== 老商品：SKU 状态对比 =====
            prev_skus = prev_goods.get(gid, {}).get("skus", {})
            for scd, s in skus.items():
                label = f"{s['variant']} / {s['size']}".strip(" /")
                old = prev_skus.get(scd)
                if old is not None and gid in tombstones:
                    old = dict(old, state="OUT")
                if old is None:
                    events.append({"type": "NEW", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "time": datetime.now().isoformat()})
                    logger.info(f"🆕 新SKU: {name} - {label}")
                elif old.get("state") == "UPCOMING" and s["state"] == "OK":
                    events.append({"type":"OPEN","product_name":name,"sku":label,"number":gid,"url":url,"image":image,"time":datetime.now().isoformat()})
                elif old.get("state") == "OUT" and s["state"] in ("OK", "UPCOMING"):
                    events.append({"type": "RESTOCK", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "source_sku_id": scd, "stock_hint": s.get("stock_hint", ""),
                                   "time": datetime.now(timezone.utc).isoformat()})
                    logger.info(f"📦 补货: {name} - {label}")
                elif old.get("state") in ("OK", "UPCOMING") and s["state"] == "OUT":
                    events.append({"type": "SOLD_OUT", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "source_sku_id": scd, "stock_hint": s.get("stock_hint", ""),
                                   "time": datetime.now(timezone.utc).isoformat()})
                    logger.info(f"🚨 卖空: {name} - {label}")

            # ===== 折扣检测（商品级价格下降）=====
            old_price = prev.get("_prices", {}).get(gid, 0)
            if goods_price and old_price and goods_price != old_price:
                if goods_price > old_price:
                    # ===== 价格回调检测（涨价 >=2% 触发）=====
                    rise = round((goods_price / old_price - 1) * 100)
                    if rise >= 2:
                        events.append({"type": "PRICE_UP", "product_name": name, "sku": "全色", "number": gid, "url": url, "image": image, "new_price": goods_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                        logger.info(f"📈 回调: {name} ¥{old_price:,}→¥{goods_price:,}")
                else:
                    discount = round((1 - goods_price / old_price) * 100)
                    if discount >= 2:
                        events.append({"type": "SALE", "product_name": name, "sku": "全色", "number": gid, "url": url, "image": image, "new_price": goods_price, "discount": f"{discount}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                        logger.info(f"📉 折扣: {name} ¥{old_price:,}→¥{goods_price:,}")
            merged, counts, removed = reconcile_variant_absence(
                prev_skus, skus, prior_variants.get(gid,{}), variant_round,
                catalog_verified=catalog_complete and getattr(list_goods,'variant_catalog_complete',False), whole_delisted=gid in tombstones)
            if counts:variant_counts[gid]=counts
            for scd, old in removed.items():
                label=f"{old['variant']} / {old['size']}".strip(" /")
                events.append({"type":"SOLD_OUT","product_name":name,"sku":label,
                               "source_sku_id":scd,"number":gid,"url":url,"image":image,
                               "stock_hint":"THREE_COMPLETE_OPTION_ABSENCES","absence_runs":old["absence_runs"],"time":datetime.now(timezone.utc).isoformat()})
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": merged}

        time.sleep(ITEM_DELAY)

    # 失败率防线：详情页大面积失败 → 数据不可信 → 本轮作废
    if targets and transient / len(targets) > MAX_ITEM_FAILURE_RATE:
        logger.warning(f"详情页失败率 {transient}/{len(targets)} 超阈值，本轮作废，保留旧状态")
        invalidate_all_rounds(prev, save_state)
        return

    logger.info(f"本轮完成: {len(targets)} 商品体检, {failed} 失败, {len(events)} 个变化")

    if first_run:
        logger.info(f"基线建立完成: {len(new_goods_state)} 商品已记录，下一轮开始正常监控")
    elif events:
        logger.info("库存事件待发")
    else:
        logger.info("本轮无变化")

    seen_goods |= set(new_goods_state.keys())
    final_state = {**prev, "_goods": new_goods_state, "_seen_goods": sorted(seen_goods),
                   "_prices": new_prices, VARIANT_ABSENCE_KEY:variant_counts}
    final_state.pop("_fail_count", None)
    live_keys = {gid for gid, status in observed.items() if status == "LIVE"}
    # Candidate probe only reuses this round's exact detail evidence. Missing
    # catalog rows without a bounded actual probe must not count.
    absent = ({gid: candidate for gid, candidate in candidates.items()
               if gid in observed and gid not in live_keys}
              if catalog_complete else {})
    # Empty candidates on bad directory resets all unconfirmed streaks, sends
    # no delisting mail, and still lets positively recovered exact pages clear
    # previous confirmed tombstones.
    reconcile_delists(prev, final_state, live_keys=live_keys, candidates=absent,
                      probe=lambda candidate: observed.get(candidate["code"], "UNKNOWN"),
                      send_email=send_email, brand="olive", logger=logger,
                      max_probes=max(DELIST_PROBE_LIMIT,len(absent)))
    final_state["_last_coverage"] = {
        "observed_at":datetime.now(timezone.utc).isoformat(), "catalog_complete":catalog_complete,
        "catalog_products":len(list_goods), "target_products":len(targets),
        "live_products":len(live_keys), "unknown_products":sum(v=="UNKNOWN" for v in observed.values()),
        "explicit_unavailable_products":sum(v=="DELISTED" for v in observed.values()),
        "event_count":len(events)
    }
    final_state["_pending_events"] = prev.get("_pending_events", []) + events
    save_state(final_state)
    if not first_run:
        final_state["_pending_events"] = notify_events(final_state["_pending_events"])
        save_state(final_state)
    logger.info(f"状态已保存（{len(seen_goods)} 个商品）; 覆盖={json.dumps(final_state['_last_coverage'], ensure_ascii=False)}; 待发={len(final_state['_pending_events'])}")

    destination = os.environ.get("OLIVE_STOCK_UPDATES_CSV")
    if destination and not first_run:
        try:
            from olive_stock_queue import export_stock_updates

            count = export_stock_updates(events, destination)
            logger.info("淘宝待更新记录: %d 条", count)
        except Exception:
            logger.exception("淘宝待更新清单导出失败")

    brand_destination = os.environ.get("OLIVE_BRAND_CHANGES_CSV")
    if brand_destination and not first_run:
        try:
            from olive_stock_queue import export_brand_changes

            count = export_brand_changes(events, brand_destination)
            logger.info("OLIVE 全品牌库存变化: %d 条", count)
        except Exception:
            logger.exception("OLIVE 全品牌库存变化导出失败")

if __name__ == "__main__":
    try:
        main()
    finally:
        close_browser()
