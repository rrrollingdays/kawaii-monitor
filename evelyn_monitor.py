#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
evelyn (evelyn.tokyo.jp, 仅主牌 brand_id=1，不含 An MILLE/Rilly emulie) 卖空/补货/上新/折扣监控
- 列表页 /item?brand_id=1&page=N 翻页拿全部卡片（卡片自带 data-ga_ec_goods_id=货号）
- 详情页 item_stock 对应商品 ID + 日本网购 /apis/goods/stock.json 真实数量及销售标志；严禁使用占位库存文字
- 按唯一货号(品番)抓详情页，避免重复；同品番多色一次拿全
- brand_id=1 仅 evelyn 主牌，An MILLE(2)/Rilly emulie(3) 不监控
- 邮件 + Bark 通知（微信停用，Gmail 不接收）
- 首轮仅建基线不推送
"""
import sys, os, re, json, smtplib, logging, ssl, time, html as htmlmod
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit, parse_qs
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from delist_html_evidence import fetch_evidence, evidence_kind

BASE = "https://evelyn.tokyo.jp"
BRAND = BASE + "/item?brand_id=1"
LIST_URL = BASE + "/item?brand_id=1&page={page}"
DETAIL_URL = BASE + "/item/detail/{gid}"
SMTP_SERVER = "smtp.gmail.com"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")
BLOCKED_EMAILS = {"rrrollingdays@gmail.com"}

def resolve_recipients():
    rcp = [x.strip() for x in EMAIL_TO.split(",") if x.strip()]
    rcp = [x for x in rcp if x.lower() not in BLOCKED_EMAILS]
    if not rcp and SMTP_USER:
        rcp = [SMTP_USER]
    return rcp

SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
ENABLE_WECHAT = False
BARK_URL = os.environ.get("BARK_URL", "").rstrip("/")
REQUEST_TIMEOUT = 25
PAGE_DELAY = 1.5
DETAIL_DELAY = 0.5
MAX_PAGES = 25
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/evelyn_state.json")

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
    if not ENABLE_WECHAT or not SERVERCHAN_KEY:
        return False
    url = f"https://sctapi.ftqq.com/{SERVERCHAN_KEY}.send"
    data = urlencode({"title": title[:32], "desp": desp}).encode("utf-8")
    try:
        with urlopen(Request(url, data=data, method="POST"), timeout=10) as resp:
            r = json.loads(resp.read().decode("utf-8"))
            if r.get("code") == 0:
                logger.info(f"微信推送已发送: {title}")
                return True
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

def _event_desp(events, heading):
    desp = f"### {heading}\n\n"
    for e in events:
        code_line = f"- 货号(品番): {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**\n{code_line}- 变体: {e.get('sku', '')}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _rows(events, price_col=False):
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        code_html = f'<br><span style="color:#999;font-size:12px;">货号(品番): {e["code"]}</span>' if e.get("code") else ""
        if price_col:
            last = f'<td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt","")} ¥{e["new_price"]:,}</td>'
        else:
            last = f'<td style="padding:8px;border:1px solid #ddd;">{e.get("sku","")}</td>'
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code_html}</td>{last}<td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    return rows

def notify_events(events):
    if not events:
        return []
    failed = []
    by = {}
    for e in events:
        by.setdefault(e["type"], []).append(e)

    # 上新
    if by.get("NEW"):
        ev = by["NEW"]
        subject = f"🆕 [evelyn] 上新: {ev[0]['product_name']}（货号{ev[0]['code']}）" if len(ev)==1 else f"🆕 [evelyn] {len(ev)} 个商品上新"
        title = f"[evelyn]上新:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[evelyn]{len(ev)}个上新"
        body = f'<html><body><h2 style="color:#e67e22;">🆕 [evelyn] 上新通知</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if not send_email(subject, body):
            failed.extend(ev)
        send_wechat(title, _event_desp(ev, "[evelyn] 上新通知")); send_bark(title, _event_desp(ev, "[evelyn] 上新通知"))
    # 补货
    if by.get("RESTOCK"):
        ev = by["RESTOCK"]
        subject = f"📦 [evelyn] 补货: {ev[0]['product_name']}（货号{ev[0]['code']}） - {ev[0]['sku']}" if len(ev)==1 else f"📦 [evelyn] {len(ev)} 个SKU补货"
        title = f"[evelyn]补货:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[evelyn]{len(ev)}个SKU补货"
        body = f'<html><body><h2 style="color:#27ae60;">📦 [evelyn] 补货通知</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if not send_email(subject, body):
            failed.extend(ev)
        send_wechat(title, _event_desp(ev, "[evelyn] 补货通知")); send_bark(title, _event_desp(ev, "[evelyn] 补货通知"))
    # 卖空
    if by.get("SOLD_OUT"):
        ev = by["SOLD_OUT"]
        subject = f"🚨 [evelyn] 卖空: {ev[0]['product_name']}（货号{ev[0]['code']}） - {ev[0]['sku']}" if len(ev)==1 else f"🚨 [evelyn] {len(ev)} 个SKU卖空"
        title = f"[evelyn]卖空:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[evelyn]{len(ev)}个SKU卖空"
        body = f'<html><body><h2 style="color:#e74c3c;">🚨 [evelyn] 卖空告警</h2><table style="border-collapse:collapse;">{_rows(ev)}</table></body></html>'
        if not send_email(subject, body):
            failed.extend(ev)
        send_wechat(title, _event_desp(ev, "[evelyn] 卖空告警")); send_bark(title, _event_desp(ev, "[evelyn] 卖空告警"))
    # 折扣
    if by.get("SALE"):
        ev = by["SALE"]
        subject = f"📉 [evelyn] 折扣: {ev[0]['product_name']}（货号{ev[0]['code']}） -{ev[0]['discount']}" if len(ev)==1 else f"📉 [evelyn] {len(ev)} 个商品折扣"
        title = f"[evelyn]折扣:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[evelyn]{len(ev)}个折扣"
        body = f'<html><body><h2 style="color:#c0392b;">📉 [evelyn] 折扣</h2><table style="border-collapse:collapse;">{_rows(ev, price_col=True)}</table></body></html>'
        if not send_email(subject, body):
            failed.extend(ev)
        send_wechat(title, _event_desp(ev, "[evelyn] 折扣")); send_bark(title, _event_desp(ev, "[evelyn] 折扣"))
    # 回调
    if by.get("PRICE_UP"):
        ev = by["PRICE_UP"]
        subject = f"📈 [evelyn] 回调: {ev[0]['product_name']}（货号{ev[0]['code']}） +{ev[0]['discount']}" if len(ev)==1 else f"📈 [evelyn] {len(ev)} 个商品回调"
        title = f"[evelyn]回调:{ev[0]['product_name'][:15]}" if len(ev)==1 else f"[evelyn]{len(ev)}个回调"
        body = f'<html><body><h2 style="color:#27ae60;">📈 [evelyn] 价格回调</h2><table style="border-collapse:collapse;">{_rows(ev, price_col=True)}</table></body></html>'
        if not send_email(subject, body):
            failed.extend(ev)
        send_wechat(title, _event_desp(ev, "[evelyn] 回调")); send_bark(title, _event_desp(ev, "[evelyn] 回调"))

    return failed

# ======================== 抓取与解析 ========================
def fetch_html(url, retries=3, base_delay=4):
    for attempt in range(1, retries + 1):
        try:
            req = Request(url, headers=BASE_HEADERS)
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(f"HTTP {e.code}，{delay}s 后重试 ({attempt}/{retries}): {url}")
                time.sleep(delay); continue
            raise
        except Exception:
            if attempt < retries:
                time.sleep(base_delay * (2 ** (attempt - 1))); continue
            raise

def discover_cards():
    """翻页收集全部商品卡片（仅 evelyn 主牌）。返回 {hinban: {name,price,detail,color,image}}"""
    items = {}
    prev_count = -1
    for p in range(1, MAX_PAGES + 1):
        url = LIST_URL.format(page=p) if p > 1 else BRAND
        h = fetch_html(url)
        cards = []
        # 按 goodsTile 区块切分，每个卡片自带 data-ga_ec_goods_id=货号
        for seg in re.split(r'<li data-index=', h)[1:]:
            seg = seg[:4000]
            gidm = re.search(r'data-ga_ec_goods_id="([^"]+)"', seg)
            brandm = re.search(r'data-ga_ec_goods_brand="([^"]+)"', seg)
            dm = re.search(r'href="([^"]*?/item/detail/([^/"]+)/([^?"\s]+)[^"]*)"', seg)
            if not gidm or not dm:
                continue
            brand = (brandm.group(1).strip() if brandm else "")
            # 严格过滤：仅 evelyn 主牌（brand_id=1），排除 An MILLE / Rilly emulie
            if brand.lower() != "evelyn":
                continue
            hinban = gidm.group(1).strip()
            nm = re.search(r'goodsTile__name__link"[^>]*>([^<]+)<', seg)
            pm = re.search(r'([\d,]+)円', seg)
            im = re.search(r'<img src="([^"]+/photo/[^"]+)"', seg)
            price = int(pm.group(1).replace(",", "")) if pm else 0
            image = im.group(1) if im else ""
            if image and image.startswith("/"):
                image = BASE + image
            if hinban not in items:
                items[hinban] = {
                    "name": htmlmod.unescape(nm.group(1).strip()) if nm else "",
                    "price": price, "detail": dm.group(2), "color": dm.group(3),
                    "image": image, "url": dm.group(1),
                }
            elif price and not items[hinban]["price"]:
                items[hinban]["price"] = price
        logger.info(f"列表页 p={p}: 累计 {len(items)} 品番")
        if len(items) == prev_count:   # 连续两页无新增 → 到底
            break
        prev_count = len(items)
        time.sleep(PAGE_DELAY)
    return items

def parse_item_stock(h):
    """Official product data used by the browser's item_detail.js."""
    m = re.search(r'\bconst\s+item_stock\s*=\s*(\{.*?\});', h, re.S)
    if not m:
        raise ValueError("missing item_stock")
    # The public JS object contains trailing commas; strip them only outside strings.
    raw = re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',
                 lambda x: x.group(0) if x.group(0).startswith('"') else '',
                 m.group(1))
    obj = json.loads(raw)
    if not isinstance(obj.get("colors"), list) or not obj["colors"]:
        raise ValueError("empty item_stock colors")
    return obj

def parse_live_stocks(h, detail, fetch=fetch_html):
    """Read the same Japan-store stock endpoint and sale flags as the official UI.
    A missing/invalid response is UNKNOWN, never a positive or zero-stock guess.
    """
    st = re.search(r"\bvar\s+store_id\s*=\s*['\"](\d+)['\"]", h)
    if not st or st.group(1) != "1":
        raise ValueError("not Japanese store 1")
    if not re.fullmatch(r"1_1_[A-Za-z0-9-]+_\d+", detail):
        raise ValueError("invalid evelyn detail code")
    obj = parse_item_stock(h)
    api = BASE + "/apis/goods/stock.json?" + urlencode(
        {"detail_disp_manage_code": detail, "store_id": "1"})
    result = json.loads(fetch(api))
    if result.get("status") != "success" or not isinstance(result.get("list"), list):
        raise ValueError("stock API not successful")
    lookup = {}
    for row in result["list"]:
        gid = str(row["goods_id"])
        store = row.get("goods_store_stocks") or {}
        v = (store.get("1") or {}).get("1")
        if not isinstance(v, dict) or "stock" not in v:
            continue
        qty = v["stock"]
        if isinstance(qty, bool) or not re.fullmatch(r"\d+", str(qty)):
            raise ValueError("invalid real stock")
        if gid in lookup:
            raise ValueError("duplicate goods id")
        lookup[gid] = int(qty)
    stocks = {}
    seen_ids = set()
    for color in obj["colors"]:
        cc = str(color.get("color_code", "")).strip()
        if not cc or not isinstance(color.get("sizes"), list) or not color["sizes"]:
            raise ValueError("invalid color or sizes")
        for size in color["sizes"]:
            gid = str(size.get("goods_id", ""))
            sn = str(size.get("size_name", "")).strip()
            selling, end = str(size.get("is_selling")), str(size.get("is_selling_end"))
            if not gid or gid not in lookup or gid in seen_ids or not sn or selling not in ("","0","1") or end not in ("","0","1"):
                raise ValueError("invalid or missing matched SKU stock/sale flags")
            seen_ids.add(gid)
            key = f"色{cc}-{sn}"
            if key in stocks:
                raise ValueError("duplicate color-size key")
            stocks[key] = lookup[gid] > 0 and selling == "1" and end == "1"
    if not stocks:
        raise ValueError("empty real stocks")
    return stocks

def parse_detail(detail):
    """Parse code and actual online color/size stock, not static placeholder text."""
    h = fetch_html(DETAIL_URL.format(gid=detail))
    m = re.search(r'<th>\s*品番\s*</th>\s*<td>([^<]+)</td>', h)
    hinban = m.group(1).strip() if m else ""
    if not hinban or not detail.startswith("1_1_" + hinban + "_"):
        raise ValueError("detail code mismatch")
    return hinban, parse_live_stocks(h, detail)

def probe_delisted(candidate):
    # Official detail route recorded by a previous successful exact code parse.
    url = candidate["url"]
    status, final, body = fetch_evidence(url, BASE_HEADERS)
    verdict = evidence_kind("evelyn", url, status, final, body)
    if verdict != "DELISTED":
        return "UNKNOWN"
    # A republished product can get a new suffix; exact official keyword search
    # must not show the old code under another product route.
    query_url = BASE + "/item?" + urlencode({"brand_id": "1", "freeword": candidate["code"]})
    search_status, search_final, page = fetch_evidence(query_url, BASE_HEADERS)
    if (search_status != 200 or urlsplit(search_final).hostname != urlsplit(BASE).hostname
            or urlsplit(search_final).path != "/item"
            or parse_qs(urlsplit(search_final).query).get("freeword") != [candidate["code"]]
            or "evelyn" not in page or "goodsTile" not in page):
        return "UNKNOWN"
    codes = set(re.findall(r'data-ga_ec_goods_id="([^"]+)"', page))
    links = re.findall(r'/item/detail/[^/"\s?]+', page)
    if candidate["code"] in codes or any(re.search(r"_" + re.escape(candidate["code"]) + r"_\d+$", link) for link in links):
        return "LIVE"
    # The site's explicit exact detail error is the affirmative evidence.
    # Search nonappearance only cross-checks a possible new route.
    return "DELISTED"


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

def main():
    if "--test-notify" in sys.argv:
        url = DETAIL_URL.format(gid="1_1_EVE-440_1")
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】センターリボンセットアップ", "code": "EVE-440", "sku": "色07-F", "url": url, "image": ""},
            {"type": "RESTOCK", "product_name": "【测试-补货】レース使いビッグリボンリブトップス", "code": "EVM-831", "sku": "色09-F", "url": url, "image": ""},
            {"type": "NEW", "product_name": "【测试-上新】リボンシャツドッキングニット", "code": "EVE-449", "sku": "色11-F", "url": url, "image": ""},
            {"type": "SALE", "product_name": "【测试-折扣】オリジナルビジューコート", "code": "EVT-197", "sku": "色02-S", "url": url, "image": "", "new_price": 9900, "discount": "50%", "compare_txt": "~~¥19,800~~ →"},
        ])
        return

    try:
        items = discover_cards()
    except Exception:
        logger.exception("商品目录读取失败，保留旧状态")
        invalidate_round(load_state(), save_state)
        return
    if not items:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        invalidate_round(load_state(), save_state)
        return

    prev = load_state()
    seen = set(prev.get("_seen", []))
    product_states = {k: v for k, v in prev.items() if not k.startswith("_")}
    if not seen and product_states:
        seen = set(product_states.keys())
    is_baseline = not product_states

    confirmed = confirmed_keys(prev)
    seen.update(confirmed)
    current = {}
    events = []
    for i, (hinban, info) in enumerate(items.items()):
        try:
            parsed_code, stocks = parse_detail(info["detail"])
        except Exception as e:
            logger.warning("实时库存无法核实，保留旧状态: %s (%s)", hinban, e)
            time.sleep(DETAIL_DELAY); continue
        if parsed_code != hinban or not stocks:
            # 详情页无库存字段，跳过该品番，避免误判卖空
            logger.warning(f"无库存字段，跳过: {hinban} {info['name']}")
            time.sleep(DETAIL_DELAY); continue
        url = info["url"]
        cur = {"name": info["name"], "hinban": hinban,
               "price": info["price"], "image": info["image"], "stocks": stocks,
               "official_url": DETAIL_URL.format(gid=info["detail"])}
        current[hinban] = cur

        prev_info = prev.get(hinban, {})
        prev_stocks = prev_info.get("stocks", {}) if isinstance(prev_info, dict) else {}

        # 上新
        if hinban not in seen:
            seen.add(hinban)
            if not is_baseline:
                first_sku = next(iter(stocks.keys()), "全色")
                events.append({"type": "NEW", "product_name": info["name"], "code": hinban, "sku": first_sku, "url": url, "image": info["image"]})
                logger.info(f"🆕 上新: {info['name']} ({hinban})")

        # 卖空/补货
        if not is_baseline and prev_stocks:
            for sn, available in stocks.items():
                was = False if hinban in confirmed else prev_stocks.get(sn, True)
                if available and not was:
                    events.append({"type": "RESTOCK", "product_name": info["name"], "code": hinban, "sku": sn, "url": url, "image": info["image"]})
                    logger.info(f"📦 补货: {info['name']} - {sn}")
                elif not available and was:
                    events.append({"type": "SOLD_OUT", "product_name": info["name"], "code": hinban, "sku": sn, "url": url, "image": info["image"]})
                    logger.info(f"🚨 卖空: {info['name']} - {sn}")

        # 折扣/回调
        if not is_baseline and prev_info.get("price"):
            old_price = prev_info["price"]; new_price = info["price"]
            if new_price and new_price != old_price:
                if new_price > old_price:
                    rise = round((new_price / old_price - 1) * 100)
                    if rise >= 2:
                        events.append({"type": "PRICE_UP", "product_name": info["name"], "code": hinban, "sku": "全色", "url": url, "image": info["image"], "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →"})
                        logger.info(f"📈 回调: {info['name']} ¥{old_price:,}→¥{new_price:,}")
                else:
                    discount = round((1 - new_price / old_price) * 100)
                    if discount >= 2:
                        events.append({"type": "SALE", "product_name": info["name"], "code": hinban, "sku": "全色", "url": url, "image": info["image"], "new_price": new_price, "discount": f"{discount}%", "compare_txt": f"¥{old_price:,} →"})
                        logger.info(f"📉 折扣: {info['name']} ¥{old_price:,}→¥{new_price:,}")
        time.sleep(DETAIL_DELAY)

    logger.info(f"本轮扫描完成: {len(current)} 个商品, {len(events)} 个变化")

    # 兜底：保留未扫到的旧状态
    final_state = {k: v for k, v in prev.items() if k.startswith("_")}
    for gid, cur in current.items():
        final_state[gid] = cur
    for gid, old in prev.items():
        if not gid.startswith("_") and gid not in current and isinstance(old, dict) and old.get("stocks"):
            final_state[gid] = old
    final_state["_seen"] = sorted(seen)
    if not is_baseline:
        candidates = {}
        unresolved = []
        for code, old in product_states.items():
            if code in items or not isinstance(old, dict):
                continue
            stocks = old.get("stocks", {})
            if not any(value is True for value in stocks.values()):
                continue
            url = old.get("official_url", "")
            # Legacy states retained only the code, not the detail locator.
            # Never reconstruct suffixes: earlier code EVE-398 redirected from _1 to _2.
            if (urlsplit(url).hostname != urlsplit(BASE).hostname or
                    not urlsplit(url).path.startswith("/item/detail/")):
                unresolved.append(code)
                continue
            candidates[code] = {"code": code, "name": old.get("name", code),
                                "url": url, "skus": list(stocks)}
        if unresolved:
            logger.info("历史 Evelyn 货号缺精确官方详情地址，待人工复核，未判下架: %s",
                        ", ".join(sorted(unresolved)))
        reconcile_delists(prev, final_state, live_keys=set(current), candidates=candidates,
                          probe=probe_delisted, send_email=send_email, brand="evelyn",
                          logger=logger)
    # Keep unsent, still-current events; do not retry stale sellouts/restocks.
    waiting = []
    ready = {}
    for e in (prev.get("_pending_events", []) if not is_baseline else []):
        if not isinstance(e, dict) or not e.get("code") or not e.get("type"):
            continue
        cur = current.get(e["code"])
        if not cur:
            waiting.append(e); continue
        typ = e["type"]; sk = e.get("sku")
        if typ == "SOLD_OUT" and cur["stocks"].get(sk) is not False:
            continue
        if typ == "RESTOCK" and cur["stocks"].get(sk) is not True:
            continue
        if typ in ("SALE", "PRICE_UP") and cur["price"] != e.get("new_price"):
            continue
        ready[(typ, e["code"], sk, e.get("new_price"))] = e
    for e in events:
        ready[(e["type"], e["code"], e.get("sku"), e.get("new_price"))] = e
    to_send = list(ready.values())
    final_state["_pending_events"] = waiting + to_send
    save_state(final_state)

    if is_baseline:
        logger.info(f"首轮基线建立完成: {len(current)} 个商品已记录，本轮不推送")
    elif to_send:
        failed = notify_events(to_send)
        final_state["_pending_events"] = waiting + failed
        save_state(final_state)
        logger.info("库存和价格邮件待重试: %d", len(final_state["_pending_events"]))
    else:
        logger.info("本轮无变化")
    logger.info(f"状态已保存（共 {len(final_state)-1} 个商品，已见 {len(seen)} 个）")

if __name__ == "__main__":
    main()
