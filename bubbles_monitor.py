#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bubblesclothing.jp (BUBBLES) 卖空/补货/上新监控脚本
- Shopify 平台，通过全站 products.json 接口一次性获取全部商品
- 仅通过真实渲染买家购买控件判断库存；JSON仅目录与价格
- 支持卖空通知 + 补货通知 + 上新通知
- 邮件(多收件人) + 微信 + Bark(带图) 三通道通知
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from shopify_delist import confirmed_keys, is_catalog_complete, product_code, reconcile_shopify
from delist_guard import invalidate_round
from shopify_buyer_page import (catalog_url, collect_catalog_targets, monitor_render_round,
    append_live_history, confirmed_skus, confirmed_rendered_delists,
    reconcile_rendered_delists, notify_new_skus, notification_key, deliver_verified_pending, cli as buyer_cli)
from urllib.parse import urlencode, unquote

# ======================== 配置 ========================
BASE_URL = "https://bubblesclothing.jp"
COLLECTION_JSON_URL = "https://bubblesclothing.jp/products.json"
PAGE_SIZE = 250        # Shopify 单页最大值
MAX_PAGES = 3          # 最多翻 3 页（750 个商品，目前全站 144 个，1 页就够）
REQUEST_TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"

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
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/bubbles_monitor_state.json")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("bubbles-monitor")

# ======================== 网络请求 ========================
def fetch_url(url):
    """抓取 URL 返回文本"""
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "ja,en;q=0.9",
        "Accept": "application/json,*/*"
    })
    with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")

def fetch_url_with_retry(url, retries=3, base_delay=2):
    """带 429 退避重试的抓取"""
    for attempt in range(1, retries + 1):
        try:
            return fetch_url(url)
        except HTTPError as e:
            # Catalog rate-limit is a stop signal for that endpoint; historical public
            # buyer pages remain the normal independent stock check.
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))
                continue
            raise

def fetch_json(url):
    """抓取 JSON 接口"""
    text = fetch_url_with_retry(url)
    return json.loads(text)

def clean_img_url(src):
    """清理图片 URL：确保 https、清理 HTML 实体"""
    if not src:
        return ""
    if src.startswith("//"):
        src = "https:" + src
    elif src.startswith("http://"):
        src = "https://" + src[7:]
    return src.replace("&amp;", "&").split("&width")[0].split("?width")[0]

# ======================== 商品获取 ========================
_delist_catalog_complete = False


def fetch_all_products():
    """
    用全站 products.json 接口一次性获取全部商品（含 SKU 卖空状态）
    目前 144 个商品，1 页 250 上限直接拿完；商品增多自动翻页
    """
    global _delist_catalog_complete
    _delist_catalog_complete = False
    products = []
    for page in range(1, MAX_PAGES + 1):
        url = f"{COLLECTION_JSON_URL}?limit={PAGE_SIZE}&page={page}"
        try:
            data = fetch_json(url)
        except Exception as e:
            logger.warning(f"列表第 {page} 页抓取失败: {e}")
            if page == 1:
                # 首页失败，本轮数据不可信，作废
                raise
            break  # 中间页失败，用已拿到的部分（不会误报）
        if not isinstance(data, dict) or not isinstance(data.get("products"), list):
            logger.warning("目录 JSON 无有效 products 列表，禁止下架判断")
            break
        prods = data["products"]
        if not prods:
            _delist_catalog_complete = is_catalog_complete(products)
            break
        products.extend(prods)
        logger.info(f"第 {page} 页: {len(prods)} 个商品 (累计 {len(products)})")
        if len(prods) < PAGE_SIZE:
            _delist_catalog_complete = is_catalog_complete(products)
            break
    return products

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

def notify_events(events):
    """Return only event keys whose existing QQ mail channel confirmed delivery."""
    delivered=set()
    handlers={"NEW":_notify_new, "NEW_SKU":lambda batch:notify_new_skus("bubbles",batch,send_email),
              "SALE":_notify_sale,"PRICE_UP":_notify_priceup,"SOLD_OUT":_notify_soldout,"RESTOCK":_notify_restock}
    for kind,handler in handlers.items():
        rows=[e for e in events if e["type"]==kind]
        if not rows:
            continue
        try:
            if handler(rows) is True:
                delivered.update(notification_key(e) for e in rows)
        except Exception:
            logger.exception("通知失败，等待再次核验：%s",kind)
    return delivered

def _notify_sale(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📉 [bubbles] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[bubbles]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [bubbles] {len(events)} 个SKU限时折扣"
        title = f"[bubbles]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [bubbles] 限时折扣</h2><p>{len(events)} 个SKU降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [bubbles] 限时折扣\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（-{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent is True

def _notify_priceup(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📈 [bubbles] 回调: {e['product_name']} +{e['discount']}"
        title = f"[bubbles]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [bubbles] {len(events)} 个SKU价格回调"
        title = f"[bubbles]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [bubbles] 价格回调</h2><p>{len(events)} 个SKU涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [bubbles] 价格回调\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（+{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent is True

def _notify_soldout(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🚨 [bubbles] 卖空: {e['product_name']} - {e['sku']}"
        title = f"[bubbles]卖空:{e['product_name'][:15]}"
    else:
        subject = f"🚨 [bubbles] {len(events)} 个SKU卖空"
        title = f"[bubbles]{len(events)}个SKU卖空"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e74c3c;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [bubbles] 商品卖空告警</h2><p>{len(events)} 个SKU卖空:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [bubbles] 卖空告警\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent is True

def _notify_restock(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [bubbles] 补货: {e['product_name']} - {e['sku']}"
        title = f"[bubbles]补货:{e['product_name'][:15]}"
    else:
        subject = f"📦 [bubbles] {len(events)} 个SKU补货"
        title = f"[bubbles]{len(events)}个SKU补货"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📦 [bubbles] 补货通知</h2><p>{len(events)} 个SKU已补货上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [bubbles] 补货通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent is True

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [bubbles] 上新: {e['product_name']}"
        title = f"[bubbles]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [bubbles] {len(events)} 个商品上新"
        title = f"[bubbles]{len(events)}个上新"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e67e22;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [bubbles] 上新通知</h2><p>{len(events)} 个新商品上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [bubbles] 上新通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent is True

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
def main():
    if "--buyer-stock-dry-run" in sys.argv:
        buyer_cli(["bubbles",*sys.argv[sys.argv.index("--buyer-stock-dry-run")+1:]])
        return
    if "--test-notify" in sys.argv:
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试】ハイネックボタンアンサンブル", "sku": "ブラックチェック / F", "number": "bs72300", "url": "https://bubblesclothing.jp/products/bs72300", "image": "https://cdn.shopify.com/s/files/1/0718/1978/8362/files/171_F_1_76059f89-25df-4140-b465-fd60cc528abd.jpg?v=1788932934", "time": datetime.now().isoformat()},
            {"type": "RESTOCK", "product_name": "【测试】ハイネックボタンアンサンブル", "sku": "ブラウンチェック / F", "number": "bs72300", "url": "https://bubblesclothing.jp/products/bs72300", "image": "https://cdn.shopify.com/s/files/1/0718/1978/8362/files/171_F_1_76059f89-25df-4140-b465-fd60cc528abd.jpg?v=1788932934", "time": datetime.now().isoformat()},
            {"type": "SALE", "product_name": "【测试】ハイネックボタンアンサンブル", "sku": "ブラックチェック / F", "number": "bs72300", "url": "https://bubblesclothing.jp/products/bs72300", "image": "https://cdn.shopify.com/s/files/1/0718/1978/8362/files/171_F_1_76059f89-25df-4140-b465-fd60cc528abd.jpg?v=1788932934", "new_price": 8800, "discount": "30%", "compare_txt": "~~¥12,600~~ →", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试】ハイネックボタンアンサンブル", "sku": "ブラックチェック / F", "number": "bs72300", "url": "https://bubblesclothing.jp/products/bs72300", "image": "https://cdn.shopify.com/s/files/1/0718/1978/8362/files/171_F_1_76059f89-25df-4140-b465-fd60cc528abd.jpg?v=1788932934", "time": datetime.now().isoformat()},
        ])
        return

    # 目录只用于商品/规格标识与价格；旧目录失败时仍轮巡已知真实买家页。
    global _delist_catalog_complete
    _delist_catalog_complete = False
    prev = load_state()
    try:
        products = fetch_all_products() or []
    except Exception as e:
        logger.warning("目录读取异常，继续历史买家页核对: %s", e)
        products = []
        _delist_catalog_complete = False
    targets = collect_catalog_targets("bubbles", products)
    observations, schedule = monitor_render_round("bubbles", prev, targets)
    logger.info("真实买家页本轮验证 %d 个目标；其余保留旧库存，不宣称全量", len(observations))
    products = append_live_history("bubbles", products, prev, observations)
    confirmed = confirmed_rendered_delists(prev)

    # 上新检测：维护一个独立的"已见过商品"集合
    seen_urls = set(prev.get("_seen_urls", []))
    # 双保险：如果 _seen_urls 为空，但 prev 里有旧商品，用旧商品 URL 初始化
    if not seen_urls:
        seen_urls = {k for k in prev.keys() if not k.startswith("_")}
        if seen_urls:
            logger.info(f"从旧状态恢复 {len(seen_urls)} 个已见商品")

    # 首次运行判断：没有任何商品的 SKU 状态 → 建基线，不发通知
    products_with_skus = len([k for k in prev.keys() if not k.startswith("_")])
    first_run = products_with_skus == 0
    if first_run:
        logger.info("首次运行：建立基线状态，本轮不发通知")
    else:
        logger.info(f"bubbles 监控启动: 本轮目录/历史条目 {len(products)}，实测仅已报告的购买页 (已有状态 {products_with_skus} 个)")

    new_state = {}
    new_prices = {}
    actual_prices = {}
    events = []

    for p in products:
        handle = p.get("handle", "")
        if not handle:
            continue
        url = catalog_url("bubbles", handle)

        # 只有稳定可见的真实购买控件能决定库存；目录仅供价格/图片
        variants = p.get("variants", [])
        cur = confirmed_skus(observations.get(url), buyable=False)
        cur_prices = {}
        img_by_name = {}
        for v in variants:
            vname = v.get("title") or v.get("option1") or str(v.get("id", ""))
            if not vname:
                continue
            try:
                pr = int(float(v.get("price") or 0))
                cp = int(float(v.get("compare_at_price") or 0))
            except Exception:
                pr, cp = 0, 0
            if pr:
                cur_prices[vname] = {"price": pr, "compare": cp if cp > pr else 0}
            fi = v.get("featured_image") or {}
            src = clean_img_url(fi.get("src", ""))
            if src:
                img_by_name[vname] = src
        name = p.get("title", handle)
        if cur:
            new_state[url] = {"name": name, "skus": {**prev.get(url, {}).get("skus", {}), **cur}}
        if cur_prices:
            actual_prices[url] = cur_prices
            new_prices[url] = {**prev.get("_prices", {}).get(url, {}), **cur_prices}

        # 主图
        images = p.get("images", [])
        main_image = clean_img_url(images[0].get("src", "")) if images else ""
        # 货号 = handle（bubbles 的 handle 本身就是货号，如 bs72300）
        raw_handle = unquote(handle)
        product_number = re.sub(r'-copy$|-1$|-2$', '', raw_handle)

        recovered = product_code(url, True) in confirmed
        is_new = url not in seen_urls and not recovered
        if cur or first_run:
            seen_urls.add(url)

        # 首轮建基线：只记录状态，不做事件检测
        if first_run:
            continue

        if is_new and cur:
            # ===== 上新 =====
            first_sku = next(iter(cur.keys()), "")
            sku_image = img_by_name.get(first_sku, "") or main_image
            events.append({"type": "NEW", "product_name": name, "sku": first_sku, "number": product_number, "url": url, "image": sku_image, "time": datetime.now().isoformat()})
            logger.info(f"🆕 上新: {name}")
        else:
            # ===== 卖空/补货对比 =====
            prev_skus = prev.get(url, {}).get("skus", {})
            if recovered:
                prev_skus = {label: True for label in cur}
            for sn, so in cur.items():
                sku_image = img_by_name.get(sn, "") or main_image
                if sn not in prev_skus:
                    events.append({"type":"NEW_SKU","product_name":name,"sku":sn,"number":product_number,
                                   "url":url,"image":sku_image,"status":observations[url].skus[sn],"time":datetime.now().isoformat()})
                    continue
                was = prev_skus[sn]
                if so and not was:
                    events.append({"type": "SOLD_OUT", "product_name": name, "sku": sn, "number": product_number, "url": url, "image": sku_image, "time": datetime.now().isoformat()})
                    logger.info(f"🚨 卖空: {name} - {sn}")
                elif not so and was:
                    events.append({"type": "RESTOCK", "product_name": name, "sku": sn, "number": product_number, "url": url, "image": sku_image, "time": datetime.now().isoformat()})
                    logger.info(f"📦 补货: {name} - {sn}")

        # ===== 折扣检测（新商品本轮只记录价格，次轮起对比）=====
        if is_new:
            continue
        prev_prices = prev.get("_prices", {}).get(url, {})
        for sn, cp_info in cur_prices.items():
            old_p = prev_prices.get(sn)
            if not old_p:
                continue
            old_price = old_p.get("price", 0)
            new_price = cp_info["price"]
            if not old_price or new_price == old_price:
                continue
            if new_price > old_price:
                # ===== 价格回调检测（涨价 >=2% 触发）=====
                rise = round((new_price / old_price - 1) * 100)
                if rise < 2:   # 忽略 <2% 微调
                    continue
                sku_image = img_by_name.get(sn, "") or main_image
                events.append({"type": "PRICE_UP", "product_name": name, "sku": sn, "number": product_number, "url": url, "image": sku_image, "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                logger.info(f"📈 回调: {name} - {sn} ¥{old_price:,}→¥{new_price:,}")
                continue
            compare = cp_info.get("compare") or 0
            if compare and compare > new_price:
                base_price, compare_txt = compare, f"~~¥{compare:,}~~ →"
            else:
                base_price, compare_txt = old_price, f"¥{old_price:,} →"
            discount = round((1 - new_price / base_price) * 100)
            if discount < 2:   # 忽略 <2% 的微调（防含税调整误报）
                continue
            sku_image = img_by_name.get(sn, "") or main_image
            events.append({"type": "SALE", "product_name": name, "sku": sn, "number": product_number, "url": url, "image": sku_image, "new_price": new_price, "discount": f"{discount}%", "compare_txt": compare_txt, "time": datetime.now().isoformat()})
            logger.info(f"📉 折扣: {name} - {sn} ¥{old_price:,}→¥{new_price:,}")

    logger.info(f"本轮扫描完成: {len(new_state)} 个商品, {len(events)} 个变化")

    if first_run:
        logger.info(f"基线建立完成: {len(new_state)} 个商品已记录，下一轮开始正常监控")
    elif not events:
        logger.info("本轮无变化")

    # 合并旧状态（保留已下架商品的旧数据，防止误报）
    final_state = dict(prev)
    final_state.update(new_state)
    final_state["_seen_urls"] = sorted(seen_urls)
    final_state["_prices"] = {**prev.get("_prices", {}), **new_prices}
    final_state["_buyer_page_schedule"] = schedule
    logger.info("真实买家页覆盖：%s",schedule.get("coverage",{}))
    if not first_run:
        reconcile_rendered_delists(prev, final_state, observations, brand="bubbles",
                                  catalog_complete=_delist_catalog_complete,
                                  catalog_targets=targets, logger=logger, send_email=send_email)
        def price_matches(event):
            row=actual_prices.get(event["url"],{}).get(event["sku"])
            return None if row is None else row["price"]==event.get("new_price")
        deliver_verified_pending(prev,final_state,events,observations,notify_events,
                                 brand="bubbles",logger=logger,price_matches=price_matches)
    save_state(final_state)
    logger.info(f"状态已保存（已记录 {len(seen_urls)} 个商品）")

if __name__ == "__main__":
    main()
