#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
palcloset.jp / one after another NICE CLAUP 卖空/补货/上新监控脚本
- 派生自 olive 监控（同 Palcloset 平台），品牌码 niceclaup，全站约 240 商品/6 页
- v1 用列表页 SKU 集合做"出现/消失"检测 → 误报严重：
  Palcloset 列表页不反映库存状态（全卖空商品仍挂在列表），
  且列表有 CDN 显示抖动（同一 SKU 时隐时现）→ 卖空/补货交替误报
- v2 改为详情页真相源：
  * 列表页（4页）只用于发现商品 ID 集合 + 新商品
  * 每个商品的详情页是服务端渲染的稳定数据：颜色×尺码×在庫あり/在庫なし
  * 每轮全量体检（约 153 商品 = 157 请求），状态翻转才发通知
- 防抖动三重保险：
  * 只有日本官网明确显示商品不展示，且连续 3 轮确认，才发送整款下架复核通知；抓取/解析失败保留旧状态
  * 一轮内详情页失败率 >30% → 本轮作废（数据不可信）
  * 通知只在 OK↔OUT 真实翻转时发，列表抖动不再产生事件
- 邮件(多收件人) + 微信 + Bark(带图) 三通道通知
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit
from pal_buyer_evidence import read_buyer_page, merge_history, reset_round, ScanBlocked, close_browser, fetch_public_html, parse_catalog_cards, scan_round_id, reconcile_variant_absence, ambiguous_variant_identity, clear_variant_absence, VARIANT_ABSENCE_KEY, variant_absence_note, option_identity
from html import unescape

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
BRAND = "niceclaup"
LIST_URL = f"{BASE_URL}/display/display/?mode=zSearch&SearchItem.SORT_KEY=RELEASE_DM&b={BRAND}"
MAX_PAGES = 8            # 列表页最多翻 8 页（当前 6 页够用）
REQUEST_TIMEOUT = 25
LIST_PAGE_DELAY = 3      # 列表页翻页间隔
ITEM_DELAY = 1.2         # 详情页请求间隔（0.4s 会触发网站限流，返回拦截页导致解析为空）
MAX_ITEM_FAILURE_RATE = 0.30   # 一轮内详情页失败率超 30% → 本轮作废
ITEM_FAIL_CONFIRM = 3    # 连续 3 轮官方明确不展示，发送一次下架复核通知
ITEM_OK = "OK"
ITEM_TRANSIENT = "TRANSIENT"
ITEM_UNAVAILABLE = "UNAVAILABLE"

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
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/niceclaup_state.json")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("niceclaup-monitor")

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

def fetch_list_goods():
    def read_catalog(url, max_pages, require_total=True):
        out={}; cards=0; first_total=None; expected_last=None
        for page in range(1,max_pages+1):
            source=fetch_url_with_retry(f"{url}&p={page}")
            goods, n, total, last=parse_catalog_cards(source,page,"one after another NICE CLAUP")
            if require_total and total is None:
                raise ValueError("目录总数缺失")
            if page==1:
                first_total=total
                expected_last=last
            elif total!=first_total or last!=expected_last:
                raise ValueError("目录分页/总数发生波动")
            cards+=n
            for gid,info in goods.items():
                out.setdefault(gid,{**info,"url":f"{BASE_URL}/display/item/{gid}/?b={BRAND}"})
            if page==last:
                if first_total is not None and cards!=first_total:
                    raise ValueError("目录卡片数量不完整")
                return out
            time.sleep(LIST_PAGE_DELAY)
        raise ValueError("目录分页上限，不采用残缺结果")
    out=read_catalog(LIST_URL,MAX_PAGES)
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
        skus[sku_m.group(1)] = {"variant": cur_color, "size": size, "state": state}
    # 商品级价格（税抜，服务端渲染的隐藏字段，打折时同步变化）
    goods_price = 0
    pm = re.search(r'name="parteGoodsSalePrice"\s+value="(\d+)"', html)
    if pm:
        goods_price = int(pm.group(1))
    return skus, goods_price

def fetch_item_state(gid):
    skus, price, status = read_buyer_page(f"{BASE_URL}/display/item/{gid}/?b={BRAND}", gid)
    if status == "LIVE":
        return skus, price, ITEM_OK
    if status == "DELISTED":
        return None, 0, ITEM_UNAVAILABLE
    return None, 0, ITEM_TRANSIENT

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
        subject = f"📉 [nice claup] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[nice claup]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [nice claup] {len(events)} 个商品限时折扣"
        title = f"[nice claup]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [NICE CLAUP] 限时折扣</h2><p>{len(events)} 个商品降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [nice claup] 限时折扣\n\n"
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
        subject = f"📈 [nice claup] 回调: {e['product_name']} +{e['discount']}"
        title = f"[nice claup]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [nice claup] {len(events)} 个商品价格回调"
        title = f"[nice claup]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [NICE CLAUP] 价格回调</h2><p>{len(events)} 个商品涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [nice claup] 价格回调\n\n"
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
        subject = f"🚨 [nice claup] 卖空: {e['product_name']} - {e['sku']}"
        title = f"[nice claup]卖空:{e['product_name'][:15]}"
    else:
        subject = f"🚨 [nice claup] {len(events)} 个SKU卖空"
        title = f"[nice claup]{len(events)}个SKU卖空"
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [NICE CLAUP] 商品卖空</h2><p>{len(events)} 个SKU卖空:</p><table style="border-collapse:collapse;">{_event_rows(events, "#e74c3c")}</table>{variant_absence_note(events)}</body></html>'
    desp = "### [nice claup] 卖空\n\n" + _event_desp(events)+variant_absence_note(events,html_format=False)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_restock(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [nice claup] 补货: {e['product_name']} - {e['sku']}"
        title = f"[nice claup]补货:{e['product_name'][:15]}"
    else:
        subject = f"📦 [nice claup] {len(events)} 个SKU补货"
        title = f"[nice claup]{len(events)}个SKU补货"
    body = f'<html><body><h2 style="color:#27ae60;">📦 [NICE CLAUP] 补货通知</h2><p>{len(events)} 个SKU补货:</p><table style="border-collapse:collapse;">{_event_rows(events, "#27ae60")}</table></body></html>'
    desp = "### [nice claup] 补货通知\n\n" + _event_desp(events)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [nice claup] 上新: {e['product_name']} - {e['sku']}"
        title = f"[nice claup]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [nice claup] {len(events)} 个SKU上新"
        title = f"[nice claup]{len(events)}个上新"
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [NICE CLAUP] 上新通知</h2><p>{len(events)} 个SKU上新:</p><table style="border-collapse:collapse;">{_event_rows(events, "#e67e22")}</table></body></html>'
    desp = "### [nice claup] 上新通知\n\n" + _event_desp(events)
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_delisted(events):
    subject = f"⚠️ [nice claup] {len(events)} 款日本官网整款下架（待复核）"
    title = f"[nice claup] {len(events)}款官网下架待复核"
    body = f'<html><body><h2>日本官网明确商品不展示（连续 {ITEM_FAIL_CONFIRM} 轮）</h2><p>以下为上次记录的颜色/尺码及 SKU 编号，非逐规格卖空通知；请复核日本官网及预约库存，勿修改国内现货。</p><table style="border-collapse:collapse;">{_event_rows(events, "#c0392b")}</table></body></html>'
    desp = "### [nice claup] 日本官网整款下架，待复核\n\n" + _event_desp(events)
    # 先确认 QQ 邮件通道提交成功；失败则保留待通知，避免静默丢失。
    if not send_email(subject, body):
        return False
    send_wechat(title, desp)
    send_bark(title, desp)
    return True

def _notify_open(events):
    subject = f"🔔 [nice claup] {len(events)} 个SKU正式开售"
    body = f'<html><body><h2>{subject}</h2><table>{_event_rows(events, "#27ae60")}</table></body></html>'
    return send_email(subject, body)

def notify_events(events):
    pending=[]
    for kind, notify in (("NEW", _notify_new), ("SALE", _notify_sale),
                         ("PRICE_UP", _notify_priceup), ("SOLD_OUT", _notify_soldout),
                         ("RESTOCK", _notify_restock), ("OPEN", _notify_open), ("DELISTED", _notify_delisted)):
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

# Historical official supplier identities recovered from archived public buyer-page
# inventory identity records, not historic stock values. All seven SIDs were
# absent in repeated COMPLETE live buyer option tables on 2026-12-31.
# No seller references/prices/stock values are included. This is a narrow
# historical tombstone, so restoring it does NOT emit another sold-out mail.
HISTORICAL_REMOVED_IDENTITIES = {
    "0162050160": {"01620501603":("ブラウン","FREE"), "01620501602":("ピンク","FREE")},
    "OAA1062413A0210": {"30155959":("アイボリー","S")},
    "OAA1062409A0291": {"30160019":("アイボリー","F")},
    "0162090220": {"01620902205":("イエロー","FREE")},
    "OAA1062412A0263": {"30159710":("サックスブルー","F")},
    "0162010110": {"01620101102":("アイボリー","2")},
}
HISTORICAL_IDENTITY_ARCHIVE = "ed4d37da7d47919aa355ef6cdb5930d762ab9dab"
HISTORICAL_ABSENCE_OBSERVED_UTC = ("2026-12-31T13:33Z","2026-12-31T13:37Z","2026-12-31T13:46Z")

def restore_verified_removed_history(gid, old, current):
    """Idempotently recover only proven removed official SIDs on a healthy page."""
    if gid not in HISTORICAL_REMOVED_IDENTITIES or not getattr(current,'absence_complete',False):
        return old
    # Never introduce a historical identity while the current page/status is uncertain.
    if not current or any(row.get('state') not in ('OK','UPCOMING','OUT') for row in current.values()):
        return old
    result=dict(old)
    for sid,(color,size) in HISTORICAL_REMOVED_IDENTITIES[gid].items():
        if sid in result:
            continue # existing known identity/state is authoritative
        historic={"variant":color,"size":size,"state":"OUT","missing":True,
                  "evidence":"ARCHIVED_ID_AND_THREE_COMPLETE_OPTION_ABSENCES",
                  "identity_archive":HISTORICAL_IDENTITY_ARCHIVE,
                  "absence_observed_utc":list(HISTORICAL_ABSENCE_OBSERVED_UTC)}
        # Current replacement/renamed SID or same SID with changed labels is
        # ambiguous. Do not seed it until exact supplier identity is resolved.
        if sid in current and option_identity(current[sid])!=option_identity(historic):
            continue
        if any(other!=sid and option_identity(row)==option_identity(historic) for other,row in current.items()):
            continue
        candidate={**result,sid:historic}
        if ambiguous_variant_identity(candidate,current):
            continue
        result=candidate
    return result

# ======================== 主逻辑 ========================
def main():
    if "--test-notify" in sys.argv:
        notify_events([
            {"type": "RESTOCK", "product_name": "【测试-补货】フリルレースブラウス", "sku": "ミント / FREE", "number": "OAA1071104A0001", "url": "https://www.palcloset.jp/display/item/OAA1071104A0001/", "image": "https://contents.palcloset.jp/static/images/item/360/759791_3113276_1.jpg", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试-上新】リボンドロストバッグ", "sku": "ブラウン / FREE", "number": "OAA1071112A0005", "url": "https://www.palcloset.jp/display/item/OAA1071112A0005/", "image": "https://contents.palcloset.jp/static/images/item/360/759786_3113179_1.jpg", "time": datetime.now().isoformat()},
        ])
        return

    # ===== 第 1 步：列表页发现商品集合 =====
    try:
        list_goods = fetch_list_goods()
    except Exception as e:
        logger.warning(f"列表页抓取失败: {e}，本轮作废，保留旧状态")
        reset_round(load_state(), save_state)
        return
    if len(list_goods) < 10:
        logger.warning(f"列表仅 {len(list_goods)} 商品，数据异常，本轮作废")
        reset_round(load_state(), save_state)
        return

    prev = load_state()
    prev_goods = prev.get("_goods", {})           # {gid: {"name","image","url","skus":{}}}
    seen_goods = set(prev.get("_seen_goods", list(prev_goods.keys())))
    # 老版 _fail_count 混合了各种失败，不能继承为明确下架证据。
    unavailable_count = dict(prev.get("_unavailable_count", {}))
    delisted = set(prev.get("_delisted", []))

    # 目标集合 = 当轮列表 ∪ 历史见过（新商品自动纳入；列表抖动不再影响覆盖）
    targets = sorted(set(list_goods.keys()) | seen_goods)
    first_run = not (prev_goods or seen_goods)
    logger.info(f"{'首次运行' if first_run else 'niceclaup 启动'}: 本轮体检 {len(targets)} 个商品 (列表发现 {len(list_goods)})")

    events = []
    variant_round = scan_round_id()
    variant_counts = {}
    prior_variants = prev.get(VARIANT_ABSENCE_KEY, {})
    new_goods_state = {}
    new_prices = dict(prev.get("_prices", {}))
    failed = 0
    newly_unavailable = 0
    consec_fail = 0   # 连续失败计数（限流退避用）

    for gid in targets:
        info = list_goods.get(gid) or prev_goods.get(gid, {})
        try:
            skus, goods_price, status = fetch_item_state(gid)
        except ScanBlocked:
            reset_round(prev, save_state)
            logger.warning("真实购买页验证受阻，停止本轮；不发通知、不改库存")
            return
        if status == ITEM_OK and ambiguous_variant_identity(prev_goods.get(gid, {}).get("skus", {}), skus):
            status = "UNKNOWN"
            logger.warning("规格身份疑似替换，本轮保留: %s", gid)
        if status != ITEM_OK:
            if gid in prev_goods:
                # 无论哪种失败都保留最后健康 SKU、名称和价格，不删除监控身份。
                new_goods_state[gid] = prev_goods[gid]
            if status == ITEM_UNAVAILABLE and gid not in list_goods:
                consec_fail = 0
                if gid not in delisted:
                    newly_unavailable += 1
                unavailable_count[gid] = min(ITEM_FAIL_CONFIRM, unavailable_count.get(gid, 0) + 1)
                if (unavailable_count[gid] >= ITEM_FAIL_CONFIRM
                        and gid in prev_goods and gid not in delisted):
                    old = prev_goods[gid]
                    labels = [
                        f"{v.get('variant', '')} / {v.get('size', '')} (SKU {scd})"
                        for scd, v in old.get("skus", {}).items()
                    ]
                    events.append({"type": "DELISTED", "product_name": old.get("name", ""),
                                   "sku": "；".join(labels) or "无历史规格", "number": gid,
                                   "url": f"{BASE_URL}/display/item/{gid}/?b={BRAND}",
                                   "image": old.get("image", ""), "time": datetime.now().isoformat()})
                    delisted.add(gid)
                    logger.warning(f"日本官网连续明确不展示，整款下架待复核: {gid}")
            else:
                # 超时、403/429/503、没有明确提示的404以及解析为空都不能累计下架证据。
                unavailable_count.pop(gid, None)
                failed += 1
                consec_fail += 1
                if consec_fail >= 3:
                    logger.warning(f"连续 {consec_fail} 个详情页失败，疑似限流，冷却 45s 后继续")
                    time.sleep(45)
                    consec_fail = 0
            time.sleep(ITEM_DELAY)
            continue

        consec_fail = 0
        unavailable_count.pop(gid, None)
        was_delisted = gid in delisted
        delisted.discard(gid)
        if goods_price:
            new_prices[gid] = goods_price
        name = info.get("name", "")
        image = info.get("image", "")
        url = info.get("url", f"{BASE_URL}/display/item/{gid}/")

        if first_run:
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": skus}
        elif gid not in prev_goods and gid not in seen_goods:
            # ===== 新商品 =====
            first_sku = next(iter(skus.values()), {})
            sku_label = f"{first_sku.get('variant','')} / {first_sku.get('size','')}".strip(" /")
            events.append({"type": "NEW", "product_name": name, "sku": sku_label,
                           "number": gid, "url": url, "image": image,
                           "time": datetime.now().isoformat()})
            logger.info(f"🆕 上新: {name} ({len(skus)} SKU)")
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": skus}
        elif gid not in prev_goods:
            # 旧版本可能已删除基线，但历史见过的身份不再作为新品通知。
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": skus}
        else:
            # ===== 老商品：SKU 状态对比 =====
            prev_skus = restore_verified_removed_history(gid, prev_goods.get(gid, {}).get("skus", {}), skus)
            for scd, s in skus.items():
                label = f"{s['variant']} / {s['size']}".strip(" /")
                old = prev_skus.get(scd)
                if old is None:
                    events.append({"type": "NEW", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "time": datetime.now().isoformat()})
                    logger.info(f"🆕 新SKU: {name} - {label}")
                elif old.get("state") == "UPCOMING" and s["state"] == "OK":
                    events.append({"type":"OPEN","product_name":name,"sku":label,"number":gid,"url":url,"image":image,"time":datetime.now().isoformat()})
                elif (old.get("state") == "OUT" or was_delisted) and s["state"] in ("OK", "UPCOMING"):
                    events.append({"type": "RESTOCK", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "time": datetime.now().isoformat()})
                    logger.info(f"📦 补货: {name} - {label}")
                elif old.get("state") in ("OK", "UPCOMING") and s["state"] == "OUT":
                    events.append({"type": "SOLD_OUT", "product_name": name, "sku": label,
                                   "number": gid, "url": url, "image": image,
                                   "time": datetime.now().isoformat()})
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
                catalog_verified=True, whole_delisted=was_delisted)
            if counts:variant_counts[gid]=counts
            for scd, old in removed.items():
                label=f"{old['variant']} / {old['size']}".strip(" /")
                events.append({"type":"SOLD_OUT","product_name":name,"sku":label,
                               "source_sku_id":scd,"number":gid,"url":url,"image":image,
                               "stock_hint":"THREE_COMPLETE_OPTION_ABSENCES","absence_runs":old["absence_runs"],"time":datetime.now().isoformat()})
            new_goods_state[gid] = {"name": name, "image": image, "url": url, "skus": merged}

        time.sleep(ITEM_DELAY)

    # 失败率防线：详情页大面积失败 → 数据不可信 → 本轮作废
    # 大量商品同时首次报告不展示也可能是站点异常，和网络失败一样保守回滚。
    if targets and (failed + newly_unavailable) / len(targets) > MAX_ITEM_FAILURE_RATE:
        logger.warning(f"详情页异常率 {(failed + newly_unavailable)}/{len(targets)} 超阈值，本轮作废，保留旧状态")
        reset_round(prev, save_state)
        return

    logger.info(f"本轮完成: {len(targets)} 商品体检, {failed} 失败, {len(events)} 个变化")

    if first_run:
        logger.info(f"基线建立完成: {len(new_goods_state)} 商品已记录，下一轮开始正常监控")
    seen_goods |= set(new_goods_state.keys())
    final = {**prev, "_goods": new_goods_state, "_seen_goods": sorted(seen_goods),
             "_unavailable_count": unavailable_count, "_delisted": sorted(delisted),
             VARIANT_ABSENCE_KEY:variant_counts, "_prices": new_prices, "_pending_events":prev.get("_pending_events", [])+events}
    save_state(final)
    if not first_run:
        final["_pending_events"] = notify_events(final["_pending_events"])
        save_state(final)
    logger.info(f"状态已保存（{len(seen_goods)} 个商品）")

if __name__ == "__main__":
    try:
        main()
    finally:
        close_browser()
