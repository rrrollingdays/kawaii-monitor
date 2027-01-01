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
from buyer_headless_adapters import grl_observe
from public_buyer_chrome import PublicChrome, PublicChromeBatch, TransportLost, AccessRestricted
from buyer_page_evidence import BUYABLE, PREORDER, SOLD_OUT, UNKNOWN, whole_product_status
from rendered_variant_guard import KEY as VARIANT_GUARD, formal_run, priorities, batch_plan, advance, mark_delivered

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
    sent=set()
    for etype, fn in [("NEW",_notify_new),("SALE",_notify_sale),("PRICE_UP",_notify_priceup),
                      ("SOLD_OUT",_notify_soldout),("RESTOCK",_notify_restock)]:
        group=[e for e in events if e["type"]==etype]
        if group:
            try:
                if fn(group) is True:sent.add(etype)
            except Exception:logger.exception("邮件失败：%s",etype)
    return sent


def flush_buyer_outbox(state):
    queue=state.get("_event_outbox",[])
    if not queue:return
    sent=notify_events(queue)
    state["_event_outbox"]=[e for e in queue if e.get("type") not in sent]
    save_state(state)


def _event_desp(events, heading):
    desp = f"### {heading}\n\n"
    for e in events:
        code_line = f"- 货号: {e['code']}\n" if e.get("code") else ""
        sku_line = f"- SKU: {e['sku']}\n" if e.get("sku") else ""
        desp += f"**{e['product_name']}**\n{code_line}{sku_line}- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    return desp

def _rows(events):
    rows = ""
    for e in events:
        img = f'<img src="{e["image"]}" style="max-width:110px;max-height:140px;border:1px solid #ddd;">' if e.get("image") else ""
        code = f'<br><span style="color:#999;font-size:12px;">货号: {e["code"]}</span>' if e.get("code") else ""
        if e.get("sku"):code += f'<br>SKU: {e["sku"]}'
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
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_soldout(events): return _simple_notify(events, "🚨", "卖空", "卖空告警", "#e74c3c")
def _notify_restock(events): return _simple_notify(events, "📦", "补货", "补货通知", "#27ae60")
def _notify_new(events):     return _simple_notify(events, "🆕", "上新", "上新通知", "#e67e22")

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
        if e.get("sku"):code += f'<br>SKU: {e["sku"]}'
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
    sent=send_email(subject, body)
    if sent:
        send_wechat(title, desp)
        send_bark(title, desp)
    return sent

def _notify_sale(events):    return _price_notify(events, "降价", "📉", "#c0392b")
def _notify_priceup(events): return _price_notify(events, "涨价", "📈", "#27ae60")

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
    tmp=STATE_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f:
        json.dump(state,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(tmp,STATE_FILE)


def main():
    # Original full GRL catalogue remains discovery scope, but catalogue
    # soldout flags are never stock evidence. Actual buyer routes are rotated
    # in bounded batches; private seller product lists are not stored in repo.
    prev=load_state()
    prev_codes={k:v for k,v in prev.items() if not k.startswith("_") and isinstance(v,dict)}
    baseline=not prev_codes
    try:
        products=discover_products()
    except Exception:
        logger.exception("GRL目录读取失败，保留旧库存")
        invalidate_round(prev,save_state);return
    if not products:
        logger.warning("GRL目录为空，保留旧库存")
        invalidate_round(prev,save_state);return
    final=dict(prev);events=[];now=datetime.now().isoformat()
    for route,item in products.items():
        old=prev_codes.get(route,{})
        # Preserve last verified inventory; listing status is discovery-only.
        final[route]={**old,"name":item["name"],"price":item["price"],"image":item["image"]}
        if not baseline and not old:
            events.append({"type":"NEW","product_name":item["name"],"code":route,"url":PRODUCT_URL.format(code=route),"image":item["image"],"time":now})
        op=old.get("price");np=item["price"]
        if not baseline and op and np and op!=np:
            rate=round(abs(np/op-1)*100)
            if rate>=2:
                events.append({"type":"PRICE_UP" if np>op else "SALE","product_name":item["name"],
                  "code":route,"url":PRODUCT_URL.format(code=route),"image":item["image"],"time":now,
                  "new_price":np,"discount":("+" if np>op else "-")+str(rate)+"%",
                  "compare_txt":f"¥{op:,} →"})
    routes=sorted(route for route,item in products.items() if style_code(route,item))
    if not routes:
        logger.warning("GRL无精确实际商品route，库存未知");return
    cursor=int(prev.get("_buyer_cursor",0))%len(routes)
    limit=max(1,min(150,int(os.environ.get("GRL_BUYER_BATCH","100"))))
    if not prev.get("_buyer_transport_v2"):cursor=max(0,cursor-limit)
    run_no=formal_run(os.environ)
    guard_previous=prev.get(VARIANT_GUARD,{})
    batch=batch_plan(routes,cursor,limit,priorities(guard_previous,run_no,limit))
    scopes={}
    processed=0
    live=set();restricted=False
    absent=set(prev.get("_buyer_absent_routes",[]))
    try:
        with PublicChromeBatch(PublicChrome) as chrome:
            for route,advance_cursor in batch:
                item=final[route];style=style_code(route,item)
                if not style:continue
                try:obs=chrome.observe(grl_observe,style,route)
                except AccessRestricted:
                    restricted=True;logger.warning("GRL官网访问限制，停止本轮库存读取");break
                except TransportLost:
                    restricted=True;logger.warning("GRL本地浏览器传输中断，停止本批");break
                except Exception as exc:
                    processed=max(processed,advance_cursor);logger.warning("GRL购买控件读取未知: %s %s",style,exc);continue
                processed=max(processed,advance_cursor)
                scopes[route]={**obs.get('variant_scope',{}),'owner':style}
                if not obs.get("rows"):
                    if obs.get("page_status")==404: absent.add(route)
                    logger.warning("GRL实际买家页无可核规格: %s",style);continue
                live.add(style);absent.discard(route)
                old=prev_codes.get(route,{})
                old_skus=dict(old.get("buyer_skus",{}));new_skus=dict(old_skus)
                for colour,size,status,_ in obs["rows"]:
                    if status not in (BUYABLE,PREORDER,SOLD_OUT):continue
                    label=colour+" / "+size;sold=status==SOLD_OUT
                    before=old_skus.get(label)
                    if not baseline and type(before) is bool and before!=sold:
                        events.append({"type":"SOLD_OUT" if sold else "RESTOCK","product_name":item["name"],
                                       "code":style,"sku":label,"url":PRODUCT_URL.format(code=route),
                                       "image":item["image"],"time":now})
                    new_skus[label]=sold
                item["buyer_skus"]=new_skus
                whole=whole_product_status(row[2] for row in obs["rows"])
                if whole in (BUYABLE,SOLD_OUT) and not (whole==SOLD_OUT and any(v is False for v in new_skus.values())):
                    before=old.get("soldout");now_sold=int(whole==SOLD_OUT)
                    if not baseline and type(before) is int and before in (0,1) and before!=now_sold and not any(e.get("sku") and e.get("code")==style for e in events):
                        events.append({"type":"SOLD_OUT" if now_sold else "RESTOCK","product_name":item["name"],
                                       "code":style,"url":PRODUCT_URL.format(code=route),
                                       "image":item["image"],"time":now})
                    item["soldout"]=now_sold
                time.sleep(.75)
    except Exception as exc:
        restricted=True;logger.warning("GRL实际买家读取无法启动/继续，未知不动: %s",exc)
    final["_buyer_cursor"]=(cursor+processed)%len(routes)
    final["_buyer_transport_v2"]=True
    final["_buyer_absent_routes"]=sorted(absent)
    if not baseline and CATALOG_COMPLETE and not restricted:
        catalogue_styles={style_code(route,item) for route,item in products.items()}-{""}
        all_candidates=candidate_styles(prev_codes,products)
        previous_live=set(prev.get("_grl_delist_catalog",[]))
        recent=(set(prev.get("_grl_delist_recent",[]))|(previous_live-catalogue_styles))-catalogue_styles
        final["_grl_delist_catalog"]=sorted(catalogue_styles)
        final["_grl_delist_recent"]=sorted(recent)
        candidates={style:all_candidates[style] for style in recent if style in all_candidates}
        rows=prev.get("_delist",{}).get("records",{})
        legacy=sorted(k for k in all_candidates if k not in recent and not(rows.get(k,{}).get("confirmed") and not rows.get(k,{}).get("pending")))
        old_cursor=prev.get("_grl_delist_legacy_cursor","")
        ongoing=[k for k in legacy if rows.get(k,{}).get("streak") or rows.get(k,{}).get("pending")]
        if legacy and len(candidates)<12:
            key=ongoing[0] if ongoing else next((k for k in legacy if k>old_cursor),legacy[0])
            candidates[key]=all_candidates[key]
            final["_grl_delist_legacy_cursor"]=key
        # Even if stale catalogue still lists an item, its exact buyer route
        # may be missing. Three explicit public error rounds remain required.
        for route in absent:
            old=final.get(route,{});style=style_code(route,old)
            if not style or style in live:continue
            labels=list(old.get("buyer_skus",{})) or ["历史原商品页ID:"+route+"；颜色尺码待核"]
            candidates.setdefault(style,{"code":style,"name":old.get("name",style),"url":PRODUCT_URL.format(code=route),
               "urls":[PRODUCT_URL.format(code=route)],"skus":labels})
        reconcile_delists(prev,final,live_keys=live,candidates=candidates,probe=probe_delisted,
                          send_email=send_email,brand="GRL",logger=logger,max_probes=12)
    elif baseline and CATALOG_COMPLETE:
        final["_grl_delist_catalog"]=sorted({style_code(route,item) for route,item in products.items()}-{""})
    else:
        invalidate_round(final,lambda st:final.update(st))
    owner_routes={r:style_code(r,o) for r,o in prev_codes.items()}
    owner_routes.update({r:style_code(r,o) for r,o in products.items()})
    from collections import Counter
    owner_count=Counter(owner_routes.values())
    unique={r for r in routes if owner_routes.get(r) and owner_count[owner_routes[r]]==1}
    history,removed=advance(guard_previous,scopes,run_no,healthy=CATALOG_COMPLETE and not restricted,unique_routes=unique,run_id=os.environ.get('GITHUB_RUN_ID'))
    final[VARIANT_GUARD]=history
    final["_event_outbox"]=list(prev.get("_event_outbox",[]))+([] if baseline else events)
    save_state(final)
    flush_buyer_outbox(final)
    fresh=[]
    if not baseline:
        for route,label,identity in removed:
            item=final.get(route,{})
            before=item.get("buyer_skus",{}).get(label)
            if before is True:
                mark_delivered(history,route,label,identity,run_no);continue
            if before is not False:continue
            event={"type":"SOLD_OUT","product_name":item["name"],"code":owner_routes[route],"sku":label,
                   "url":PRODUCT_URL.format(code=route),"image":item["image"],"time":now}
            fresh.append((route,label,identity,event))
        # Only send/retry a freshly confirmed absence; leave prior stock on failure.
        if fresh and "SOLD_OUT" in notify_events([row[3] for row in fresh]):
            for route,label,identity,event in fresh:
                if mark_delivered(history,route,label,identity,run_no):
                    final[route]["buyer_skus"][label]=True
        if removed:save_state(final)
    logger.info("GRL原目录范围%s，本轮实际买家款%s，确认可读%s，未知保留，事件%s",
                len(routes),len(batch),len(live),len(events))


if __name__ == "__main__":
    main()
