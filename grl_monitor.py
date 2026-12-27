#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GRL (www.grail.bz, 自建站) 卖空/补货/上新/折扣监控脚本
- 抓全站商品列表页（约 200 页，每页 50 商品），共约 9971 商品
- 列表卡片带商品货号(/item/{code}/)、名称、价格、标签(NEW/再入荷/SOLD OUT/予約)
- 标签状态经抽样验证：SOLD OUT 标签 <=> 详情页全部"在庫なし"；无则"在庫あり"
- 事件：上新(NEW标签新增)、卖空(SOLD OUT 标签出现)、补货(SOLD OUT 标签消失)、折扣/回调(价格对比)
- 邮件 + Bark 双通道通知（微信已停用，Gmail 已过滤）
- 首轮运行仅建立基线，不推送任何通知（避免重建刷屏）
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from delist_html_evidence import fetch_evidence, evidence_kind

BASE = "https://www.grail.bz"
LIST_URL = BASE + "/disp/itemlist/?page={page}"
PRODUCT_URL = BASE + "/item/{code}/"
SMTP_SERVER = "smtp.gmail.com"
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")

# —— 邮件收件人黑名单 ——
# rrrollingdays@gmail.com 不再接收任何监控邮件（其他收件人不受影响）。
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
PAGE_DELAY = 1.5          # 翻页间隔（秒），礼貌抓取
CATALOG_COMPLETE = False
MAX_PAGES = 260           # 保险上限（9971/50≈200 页）
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/grl_state.json")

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
    if not ENABLE_WECHAT:
        return False
    if not SERVERCHAN_KEY:
        return False
    from urllib.parse import urlencode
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
    if not events:
        return
    for etype, fn in [
        ("NEW", _notify_new), ("SALE", _notify_sale), ("PRICE_UP", _notify_priceup),
        ("SOLD_OUT", _notify_soldout), ("RESTOCK", _notify_restock),
    ]:
        group = [e for e in events if e["type"] == etype]
        if group:
            fn(group)

def _event_desp(events, heading):
    desp = f"### {heading}\n\n"
    for e in events:
        code_line = f"- 货号: {e['code']}\n" if e.get("code") else ""
        desp += f"**{e['product_name']}**\n{code_line}- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _rows(events):
    rows = ""
    for e in events:
        img = f'<img src="{e["image"]}" style="max-width:110px;max-height:140px;border:1px solid #ddd;">' if e.get("image") else ""
        code = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        rows += (f'<tr><td style="padding:8px;border:1px solid #ddd;">{img}</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code}</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>')
    return rows

def _simple_notify(events, emoji, label, heading, color):
    if len(events) == 1:
        e = events[0]
        subject = f"{emoji} [GRL] {label}: {e['product_name']}（货号{e['code']}）"
        title = f"[GRL]{label}:{e['product_name'][:14]}"
    else:
        subject = f"{emoji} [GRL] {len(events)} 个商品{label}"
        title = f"[GRL]{len(events)}个{label}"
    body = (f'<html><body><h2 style="color:{color};">{emoji} [GRL] {heading}</h2>'
            f'<p>{len(events)} 个商品:</p><table style="border-collapse:collapse;">{_rows(events)}</table></body></html>')
    desp = _event_desp(events, f"[GRL] {heading}")
    send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)

def _notify_soldout(events): _simple_notify(events, "🚨", "卖空", "卖空告警", "#e74c3c")
def _notify_restock(events): _simple_notify(events, "📦", "补货", "补货通知", "#27ae60")
def _notify_new(events):     _simple_notify(events, "🆕", "上新", "上新通知", "#e67e22")

def _price_notify(events, label, emoji, color):
    if len(events) == 1:
        e = events[0]
        subject = f"{emoji} [GRL] {label}: {e['product_name']}（货号{e['code']}） {e['compare_txt']} ¥{e['new_price']:,}"
        title = f"[GRL]{label}:{e['product_name'][:12]}"
    else:
        subject = f"{emoji} [GRL] {len(events)} 个商品价格{label}"
        title = f"[GRL]{len(events)}个{label}"
    rows = ""
    for e in events:
        img = f'<img src="{e["image"]}" style="max-width:110px;max-height:140px;border:1px solid #ddd;">' if e.get("image") else ""
        code = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        rows += (f'<tr><td style="padding:8px;border:1px solid #ddd;">{img}</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}{code}</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt","")}</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;color:{color};font-weight:bold;">¥{e["new_price"]:,}（{e["discount"]}）</td>'
                 f'<td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>')
    body = (f'<html><body><h2 style="color:{color};">{emoji} [GRL] 价格{label}</h2>'
            f'<table style="border-collapse:collapse;">{rows}</table></body></html>')
    desp = f"### [GRL] 价格{label}\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e['code']}\n- {e.get('compare_txt','')} → **¥{e['new_price']:,}**（{e['discount']}）\n- [查看商品]({e['url']})\n\n"
    send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)

def _notify_sale(events):    _price_notify(events, "降价", "📉", "#c0392b")
def _notify_priceup(events): _price_notify(events, "涨价", "📈", "#27ae60")

# ======================== 抓取与解析 ========================
def fetch_html(url, retries=4, base_delay=5):
    for attempt in range(1, retries + 1):
        try:
            req = Request(url, headers=BASE_HEADERS)
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.read().decode("utf-8", "ignore")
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

def parse_page(h):
    """解析一页列表，返回 [{code,name,price,soldout,image}]"""
    out = []
    cards = re.split(r'<li>\s*<div class="card-product-01">', h)[1:]
    for c in cards:
        c = c[:3000]
        m = re.search(r'href="/item/([^"/?]+)', c)
        if not m:
            continue
        code = m.group(1)
        nm = re.search(r'class="txt-name[^"]*">\s*([^<]+)', c)
        pr = re.search(r'class="txt-price">\s*¥\s*([\d,]+)', c)
        img = re.search(r'class="image-main"[^>]*src="([^"]+)', c) or re.search(r'<img src="([^"]+)"[^>]*class="image-main"', c)
        soldout = bool(re.search(r'box-tag tag-sold"', c))
        out.append({
            "code": code,
            "name": nm.group(1).strip() if nm else "",
            "price": int(pr.group(1).replace(",", "")) if pr else 0,
            "soldout": 1 if soldout else 0,
            "image": img.group(1) if img else "",
        })
    return out

def discover_products():
    """翻页拉取全站商品"""
    global CATALOG_COMPLETE
    CATALOG_COMPLETE = False
    products = {}
    total_pages = None
    expected_count = None
    consistent = True
    page = 1
    while page <= MAX_PAGES:
        h = fetch_html(LIST_URL.format(page=page))
        mt = re.search(r'Total:(\d+)件\(PAGE(\d+)/(\d+)\)', h)
        if not mt:
            consistent = False
        elif total_pages is None:
            expected_count, reported_page, total_pages = map(int, mt.groups())
            consistent &= reported_page == page
            logger.info(f"全站 {expected_count} 商品 / {total_pages} 页")
        elif tuple(map(int, mt.groups())) != (expected_count, page, total_pages):
            consistent = False
        batch = parse_page(h)
        for it in batch:
            products[it["code"]] = it
        if page % 20 == 0 or page == 1:
            logger.info(f"已抓到第 {page}/{total_pages or '?'} 页，累计 {len(products)} 商品")
        if total_pages and page >= total_pages:
            CATALOG_COMPLETE = bool(consistent and batch and expected_count == len(products))
            break
        if not batch:
            logger.warning(f"第 {page} 页无商品，停止")
            break
        page += 1
        time.sleep(PAGE_DELAY)
    return products

# ======================== 状态管理 ========================
def style_code(code, info):
    # The image folder identifies the true base model on official GRL detail
    # (e.g. /goods/l/kz791/... -> [kz791]); raw item IDs include route suffixes.
    match = re.search(r"/goods/[a-z]/([A-Za-z0-9]+)/", info.get("image", ""))
    if not match:
        return ""
    style = match[1].lower()
    return style if code.lower().startswith(style) else ""


def candidate_styles(previous, current):
    groups = {}
    for code, old in previous.items():
        if not isinstance(old, dict):
            continue
        style = style_code(code, old)
        if not style:
            continue
        group = groups.setdefault(style, {"code": style, "name": old.get("name", style),
            "url": PRODUCT_URL.format(code=code), "urls": [], "skus": [], "was_buyable": False})
        group["urls"].append(PRODUCT_URL.format(code=code))
        # Existing GRL monitor has style-level stock only; do not fabricate SKU colors/sizes.
        group["skus"].append("历史商品页ID: " + code + "（原监控仅整款，无颜色/尺码数据）")
        group["was_buyable"] |= type(old.get("soldout")) is int and old["soldout"] == 0
    by_code = {code: style_code(code, item) for code, item in current.items()}
    active = set(by_code.values())
    unknown_codes = [code.lower() for code, style in by_code.items() if not style]
    active.update(style for style in groups
                  if any(code.startswith(style) for code in unknown_codes))
    return {style: group for style, group in groups.items()
            if style not in active and group["was_buyable"]}


def probe_delisted(candidate):
    # Only the exact prior route may be probed: /item/kz791/ returns 404
    # even for a live product /item/kz7911119/. Base-code guesses are unsafe.
    for url in candidate["urls"]:
        status, final, body = fetch_evidence(url, BASE_HEADERS)
        if evidence_kind("grl", url, status, final, body) != "DELISTED":
            return "UNKNOWN"
    return "DELISTED"


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    except Exception as e:
        logger.error(f"保存状态失败: {e}")

# ======================== 主逻辑 ========================
def main():
    if "--test-notify" in sys.argv:
        url = PRODUCT_URL.format(code="th0731119")
        _img = "https://cdn.grail.bz/images/goods/l/tr697/tr697_v12.jpg"
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】", "code": "th0731119", "url": url, "image": _img},
            {"type": "RESTOCK", "product_name": "【测试-补货】", "code": "zr14861134", "url": url, "image": _img},
            {"type": "NEW", "product_name": "【测试-上新】", "code": "pp2461119", "url": url, "image": _img},
            {"type": "SALE", "product_name": "【测试-降价】", "code": "dr6641719", "url": url, "image": _img, "new_price": 1299, "discount": "35%", "compare_txt": "~~¥1,999~~ →"},
            {"type": "PRICE_UP", "product_name": "【测试-涨价】", "code": "pm619a1119", "url": url, "image": _img, "new_price": 1999, "discount": "12%", "compare_txt": "¥1,799 →"},
        ])
        return

    try:
        products = discover_products()
    except Exception:
        logger.exception("商品目录读取失败，保留旧状态")
        invalidate_round(load_state(), save_state)
        return
    if not products:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        invalidate_round(load_state(), save_state)
        return

    prev = load_state()
    prev_codes = {k: v for k, v in prev.items() if not k.startswith("_") and isinstance(v, dict)}
    is_baseline = not prev_codes

    confirmed = confirmed_keys(prev)
    events = []
    now = datetime.now().isoformat()
    current = {}

    for code, it in products.items():
        url = PRODUCT_URL.format(code=code)
        current[code] = {"name": it["name"], "price": it["price"], "soldout": it["soldout"], "image": it["image"]}
        p = prev_codes.get(code)
        recovered = style_code(code, it) in confirmed
        if p is None:
            if not is_baseline:
                if recovered:
                    if not it["soldout"]:
                        events.append({"type": "RESTOCK", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "time": now})
                else:
                    events.append({"type": "NEW", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "time": now})
                    logger.info(f"🆕 上新: {it['name']} ({code})")
            continue
        # 卖空/补货
        was_sold = recovered or bool(p.get("soldout", 0))
        now_sold = bool(it["soldout"])
        if now_sold and not was_sold:
            events.append({"type": "SOLD_OUT", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "time": now})
            logger.info(f"🚨 卖空: {it['name']} ({code})")
        elif was_sold and not now_sold:
            events.append({"type": "RESTOCK", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "time": now})
            logger.info(f"📦 补货: {it['name']} ({code})")
        # 价格
        old_price = p.get("price", 0)
        new_price = it["price"]
        if old_price and new_price and new_price != old_price:
            if new_price > old_price:
                rise = round((new_price / old_price - 1) * 100)
                if rise >= 2:
                    events.append({"type": "PRICE_UP", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "new_price": new_price, "discount": f"+{rise}%", "compare_txt": f"¥{old_price:,} →", "time": now})
            else:
                drop = round((1 - new_price / old_price) * 100)
                if drop >= 2:
                    events.append({"type": "SALE", "product_name": it["name"], "code": code, "url": url, "image": it["image"], "new_price": new_price, "discount": f"-{drop}%", "compare_txt": f"~~¥{old_price:,}~~ →", "time": now})

    logger.info(f"本轮扫描完成: {len(current)} 个商品, {len(events)} 个变化")

    # 未扫到的商品保留旧状态（避免分页抖动导致状态丢失）
    final_state = {k: v for k, v in prev.items() if k.startswith("_")}
    for code, info in current.items():
        final_state[code] = info
    for code, old in prev_codes.items():
        if code not in final_state:
            final_state[code] = old
    if not is_baseline and CATALOG_COMPLETE:
        live_styles = {style_code(code, item) for code, item in current.items()} - {""}
        all_candidates = candidate_styles(prev_codes, current)
        previous_live = set(prev.get("_grl_delist_catalog", []))
        recent = (set(prev.get("_grl_delist_recent", [])) | (previous_live - live_styles)) - live_styles
        final_state["_grl_delist_catalog"] = sorted(live_styles)
        final_state["_grl_delist_recent"] = sorted(recent)
        candidates = {key: all_candidates[key] for key in recent if key in all_candidates}
        # Bound migration separately: only one historical absent style per
        # healthy round and complete a genuine streak before rotating.
        rows = prev.get("_delist", {}).get("records", {})
        legacy = sorted(key for key in all_candidates if key not in recent
                        and not (rows.get(key, {}).get("confirmed") and
                                 not rows.get(key, {}).get("pending")))
        cursor = prev.get("_grl_delist_legacy_cursor", "")
        ongoing = [key for key in legacy if rows.get(key, {}).get("streak") or
                   rows.get(key, {}).get("pending")]
        recent_pending = sum(not rows.get(key, {}).get("confirmed") or
                             rows.get(key, {}).get("pending") for key in candidates)
        if legacy and recent_pending < 12:
            key = ongoing[0] if ongoing else next((key for key in legacy if key > cursor), legacy[0])
            candidates[key] = all_candidates[key]
            final_state["_grl_delist_legacy_cursor"] = key
        logger.info("GRL 下架历史待核: %s（每轮最多1个），近期缺失: %s",
                    len(legacy), len(recent))
        reconcile_delists(prev, final_state,
                          live_keys=live_styles, candidates=candidates, probe=probe_delisted,
                          send_email=send_email, brand="grl", logger=logger, max_probes=12)
    elif is_baseline and CATALOG_COMPLETE:
        final_state["_grl_delist_catalog"] = sorted(
            {style_code(code, item) for code, item in current.items()} - {""})
    elif not is_baseline:
        # Incomplete pages may still positively identify a returned style;
        # they may never increment any absence streak.
        reconcile_delists(prev, final_state,
                          live_keys={style_code(code, item) for code, item in current.items()} - {""},
                          candidates={}, probe=probe_delisted, send_email=send_email,
                          brand="grl", logger=logger, max_probes=0)
        logger.warning("GRL 本轮分页数量未完整一致，暂停整款下架检查（普通库存事件不变）")
    save_state(final_state)

    if is_baseline:
        logger.info(f"首轮基线建立完成: {len(current)} 个商品已记录，本轮不推送任何通知")
    elif events:
        notify_events(events)
    else:
        logger.info("本轮无变化")
    logger.info(f"状态已保存（共 {len(final_state)} 个商品）")

if __name__ == "__main__":
    main()
