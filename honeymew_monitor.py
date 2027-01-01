#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mycolor.jp HONEY MEW 卖空/补货/上新监控脚本
- MyColor 平台，通过 productclass2 JSON 接口一次性获取全部商品
- 目录接口仅发现商品身份及 SKU 标签；绝不作为库存来源
- 真实浏览器动态购买区域逐颜色、尺码读取实际可买/售罄，未知保留旧状态
- 支持卖空通知 + 补货通知 + 上新通知
- 邮件 + 微信双通道通知
"""
import sys, os, re, json, smtplib, logging, ssl, time
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, quote, urlsplit
from delist_guard import reconcile as reconcile_delists, confirmed_keys, invalidate_round
from honeymew_rendered import scan_catalog as scan_rendered
from variant_removal_guard import absent_rows, formal_round, honey_id, norm

# ======================== 配置 ========================
BASE_URL = "https://mycolor.jp/honeymew"
PRODUCTS_API = "https://mycolor.jp/api/common-proxy/HONEYMEWWeb/productclass2"
# 商品筛选条件：HONEY MEW 全部分类、排除赠品/目录/订阅等非卖品
TAGP = ("(and mycolor.product.fku "
        "(not mycolor.hiddenset.child mycolor.product.novelty mycolor.product.catalog "
        "mycolor.product.exclude_from_list mycolor.product.subscription) "
        "(or company.product.category.honeymew.tops "
        "company.product.category.honeymew.jacket-outerwear "
        "company.product.category.honeymew.bottoms "
        "company.product.category.honeymew.skirt "
        "company.product.category.honeymew.shoes "
        "company.product.category.honeymew.bag "
        "company.product.category.honeymew.onepiece "
        "company.product.category.honeymew.setup))")
PAGE_LIMIT = 500       # 单次请求上限（网站 maxlimit=30000，422 个商品一页拿完）
REQUEST_TIMEOUT = 20
CATALOG_ACCESS_RESTRICTED=False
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
STATE_FILE = os.environ.get("STATE_FILE", "/tmp/honeymew_state.json")

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("honeymew-monitor")

# ======================== 网络请求 ========================
def fetch_url(url):
    """抓取 URL 返回文本"""
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept-Language": "ja,en;q=0.9",
        "Accept": "application/json,*/*",
        "Referer": BASE_URL + "/category_all"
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
            global CATALOG_ACCESS_RESTRICTED
            if e.code in (401,403,429):CATALOG_ACCESS_RESTRICTED=True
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

def fetch_json(url):
    """抓取 JSON 接口"""
    text = fetch_url_with_retry(url)
    return json.loads(text)

# ======================== 商品获取 ========================
def fetch_all_products():
    """
    用 productclass2 JSON 接口一次性获取全部商品
    每条记录 = 一个商品的一个颜色（sku 字段内是全部尺码）
    422 条记录只需 1 个请求
    """
    all_products = []
    ids = set()
    expected_total = None
    start = 0
    while True:
        url = (f"{PRODUCTS_API}?limit={PAGE_LIMIT}&start={start}"
               "&part.status_id=1&orderby=max_start_at~desc"
               "&with=aux,belonging_to,indexsummary"
               f"&tagp={quote(TAGP)}")
        data = fetch_json(url)
        if (not isinstance(data, dict) or data.get("success") is not True
                or data.get("statuscode") != 200 or data.get("system_status") != "normal"
                or type(data.get("total")) is not int or not isinstance(data.get("data"), list)):
            raise ValueError("MyColor 目录响应异常")
        prods, total = data["data"], data["total"]
        expected_total = total if expected_total is None else expected_total
        page_ids = [p.get("shortid") for p in prods if isinstance(p, dict)]
        if (total != expected_total or len(page_ids) != len(prods)
                or any(not isinstance(x, str) or not x for x in page_ids)
                or len(set(page_ids)) != len(page_ids) or ids.intersection(page_ids)):
            raise ValueError("MyColor 目录分页重复或不完整")
        ids.update(page_ids)
        all_products.extend(prods)
        logger.info(f"start={start}: {len(prods)} 条记录 (累计 {len(all_products)}/{total})")
        if len(all_products) == total:
            return all_products
        if len(all_products) > total or len(prods) < PAGE_LIMIT:
            raise ValueError("MyColor 目录未达到官方总数")
        start += PAGE_LIMIT

def parse_record(p):
    """
    解析一条颜色记录
    返回: {name, number, color, url, main_image, sku_images, skus}
    skus: {"颜色 / 尺码": 是否卖空}
    """
    color = p.get("color_japanese", "") or ""
    # 解析 sku 字段（JSON 字符串，每项一个尺码）
    try:
        sku_list = json.loads(p.get("sku", "[]"))
    except Exception:
        sku_list = []

    skus = {}
    prices = {}
    sku_images = {}
    sku_ids = {}
    for s in sku_list:
        # 尺码名从 tags 里取（如 XSサイズ / フリーサイズ）
        size = ""
        for t in (s.get("tags") or []):
            size = t.get("label", "") or t.get("name", "")
            break
        sku_name = f"{color} / {size}" if (color and size) else (color or size or s.get("ean", "?"))
        # Catalog SKU data is identity only, never inventory. Rendered page
        # evidence is applied separately; UNKNOWN leaves previous stock alone.
        skus[sku_name] = None
        ean=str(s.get("ean") or "").strip()
        if ean and ean!="?":sku_ids[sku_name]=ean
        try:
            sp = int(float(s.get("sell_price") or 0))
        except Exception:
            sp = 0
        if sp:
            prices[sku_name] = sp
        img = s.get("image_url", "")
        if img and sku_name not in sku_images:
            sku_images[sku_name] = img

    # 详情页 URL（用 root 商品的 shortid）
    url = ""
    bt = p.get("belonging_to") or []
    if bt:
        url = f"{BASE_URL}/item/{bt[0].get('shortid', '')}"
    elif p.get("shortid"):
        url = f"{BASE_URL}/item/{p['shortid']}"

    # 主图
    main_image = ""
    images = p.get("images") or []
    if images:
        main_image = images[0].get("url", "") or ""

    return {
        "name": p.get("product_name", "") or p.get("root_name", "") or "?",
        "number": p.get("root_product_number", ""),
        "color": color,
        "url": url,
        "main_image": main_image,
        "sku_images": sku_images,
        "sku_ids":sku_ids,
        "skus": skus,
        "prices": prices,
    }
# ======================== 整款下架（日本官网 root） ========================
ROOT_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def root_identity(p):
    """Use the explicit root product number and linked root UUID, never title."""
    code = str(p.get("root_product_number") or "").strip().upper()
    parents = p.get("belonging_to")
    if not code or not isinstance(parents, list) or len(parents) != 1:
        return {}
    root = parents[0]
    if not isinstance(root, dict):
        return {}
    rid = root.get("shortid")
    if (not isinstance(rid, str) or not ROOT_UUID.fullmatch(rid)
            or str(root.get("product_number") or "").strip().upper() != code):
        return {}
    return {"style_code": code, "root_id": rid.lower(), "root_url": f"{BASE_URL}/item/{rid.lower()}"}


def exact_product_record(rid):
    """Read one exact MyColor record; accept only product-specific JSON 404."""
    if not isinstance(rid, str) or not ROOT_UUID.fullmatch(rid):
        return "UNKNOWN", {}
    url = f"{PRODUCTS_API}/{rid}?with=aux,belonging_to,indexsummary"
    def exact_url(value):
        a, b = urlsplit(value), urlsplit(url)
        return a.scheme == "https" and a.netloc == b.netloc and a.path == b.path
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,*/*", "Accept-Language": "ja,en;q=0.9",
                                "Referer": BASE_URL + "/category_all"})
    try:
        with urlopen(req, timeout=REQUEST_TIMEOUT) as response:
            if not exact_url(response.geturl()):
                return "UNKNOWN", {}
            payload = json.loads(response.read().decode("utf-8"))
        data = payload.get("data")
        if (payload.get("success") is True and payload.get("statuscode") == 200
                and payload.get("system_status") == "normal" and isinstance(data, dict)
                and data.get("shortid") == rid):
            return "LIVE", data
    except HTTPError as exc:
        try:
            if exc.code == 404 and exact_url(exc.geturl()):
                payload = json.loads(exc.read().decode("utf-8"))
                if (payload.get("success") is False and payload.get("status") == "Not Found"
                        and payload.get("statuscode") == 404 and payload.get("system_status") == "normal"
                        and payload.get("cause") == rid):
                    return "DELISTED", {}
        except (ValueError, OSError, AttributeError):
            pass
    except (ValueError, OSError, AttributeError):
        pass
    return "UNKNOWN", {}


def delist_candidates(state, present_codes, present_ids):
    groups = {}
    for rid, old in state.items():
        if rid.startswith("_") or not isinstance(old, dict):
            continue
        code, root = old.get("style_code"), old.get("root_id")
        if not code or not isinstance(root, str) or not ROOT_UUID.fullmatch(root):
            continue
        group = groups.setdefault(code, {"code": code, "name": old.get("name", code),
                                        "url": old["root_url"], "skus": [], "roots": set(), "active": False})
        group["roots"].add(root)
        group["skus"].extend(old.get("skus", {}).keys())
        group["active"] |= any(v is False for v in old.get("skus", {}).values())
        if rid in present_ids:
            present_codes.add(code)
    return {code: {**p, "roots": sorted(p["roots"])} for code, p in groups.items()
            if p["active"] and code not in present_codes}


def migrate_missing_identity(prev, final_state, present_ids, budget=4):
    """Old snapshots retained only color UUID. Recover root only from exact API,
    never guess from title or use a missing legacy color as a whole-style alert."""
    attempted = dict(prev.get("_delist_legacy_attempts", {}))
    round_no = int(prev.get("_delist", {}).get("round", 0)) + 1
    queue = [rid for rid, old in prev.items() if not rid.startswith("_") and rid not in present_ids
             and isinstance(old, dict) and not old.get("style_code")
             and ROOT_UUID.fullmatch(rid)
             and any(v is False for v in old.get("skus", {}).values())]
    queue.sort(key=lambda rid: (attempted.get(rid, 0), rid))
    for rid in queue[:budget]:
        attempted[rid] = round_no
        result, record = exact_product_record(rid)
        if result == "LIVE":
            meta = root_identity(record)
            if meta:
                final_state[rid] = {**final_state[rid], **meta}
                attempted.pop(rid, None)
    final_state["_delist_legacy_attempts"] = attempted
    unresolved = sum(not final_state[rid].get("style_code") for rid in queue)
    if unresolved:
        logger.warning("旧版缺真实款号/根商品链接的历史颜色=%s；逐轮补身份，不能直接发整款下架", unresolved)



def make_render_specs(products, prev):
    """Current official identities + the same bounded historical missing queue."""
    specs = {}
    for p in products:
        meta = root_identity(p)
        if not meta:
            continue
        info = parse_record(p)
        color=info["color"]
        if not color:
            continue
        sizes=[k[len(color)+3:] for k in info["skus"] if k.startswith(color+" / ")]
        if not sizes or any(not s for s in sizes):
            continue
        root=meta["root_id"]
        spec=specs.setdefault(root,{"code":meta["style_code"],"colors":{}})
        if spec["code"]!=meta["style_code"]:
            raise ValueError("catalog root identity conflict")
        if color in spec["colors"] and spec["colors"][color]!=sizes:
            raise ValueError("duplicate official color identity")
        spec["colors"][color]=sizes
    present_ids={p.get("shortid") for p in products}
    present_codes={str(p.get("root_product_number") or "").strip().upper()
                   for p in products if p.get("root_product_number")}
    candidates=delist_candidates(prev,set(present_codes),present_ids)
    old=prev.get("_delist",{}).get("records",{})
    ranked=[(k,v,old.get(k,{})) for k,v in candidates.items()
            if not old.get(k,{}).get("confirmed") or old.get(k,{}).get("pending")]
    ranked.sort(key=lambda x:(0 if x[2].get("pending") else 1 if x[2].get("streak") else 2,
                              x[2].get("last_round",0),x[0]))
    for code,candidate,_ in ranked[:12]:
        for root in candidate["roots"]:
            specs.setdefault(root,{"code":code,"colors":{}})
    return specs

def rendered_delist_probe(candidate, rendered):
    """Only the actual rendered missing page, never productclass/API existence."""
    roots=candidate["roots"]
    if not roots or len(roots)>4:
        return "UNKNOWN"
    observed=[rendered.get(root,{}) for root in roots]
    if any(row.get("code")==candidate["code"] and row.get("page_state")=="LIVE"
           for row in observed):
        return "LIVE"
    if all(row.get("code")==candidate["code"] and row.get("page_state")=="DELISTED"
           for row in observed):
        return "DELISTED"
    return "UNKNOWN"

def confirmed_stock(info, evidence):
    """Explicit official upcoming is reservable per shop policy; UNKNOWN is never a stock change."""
    if evidence.get("page_state")!="LIVE" or evidence.get("code")!=str(info["number"] or "").strip().upper():
        return {}
    out={}
    for label in info["skus"]:
        state=evidence.get("rows",{}).get(label)
        if state in ("BUYABLE","PREORDER","UPCOMING"):
            out[label]=False
        elif state=="SOLD_OUT":
            out[label]=True
    return out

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
    soldout_events = [e for e in events if e["type"] == "SOLD_OUT"]
    restock_events = [e for e in events if e["type"] == "RESTOCK"]
    new_events = [e for e in events if e["type"] == "NEW"]
    sale_events = [e for e in events if e["type"] == "SALE"]
    priceup_events = [e for e in events if e["type"] == "PRICE_UP"]
    if new_events:
        _notify_new(new_events)
    if sale_events:
        _notify_sale(sale_events)
    if priceup_events:
        _notify_priceup(priceup_events)
    delivered = {}
    if soldout_events:
        delivered["SOLD_OUT"] = (_notify_soldout(soldout_events) is True)
    if restock_events:
        delivered["RESTOCK"] = (_notify_restock(restock_events) is True)
    return delivered

def _notify_sale(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📉 [honeymew] 折扣: {e['product_name']} -{e['discount']}"
        title = f"[honeymew]折扣:{e['product_name'][:15]} -{e['discount']}"
    else:
        subject = f"📉 [honeymew] {len(events)} 个SKU限时折扣"
        title = f"[honeymew]{len(events)}个折扣"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#c0392b;font-weight:bold;">¥{e["new_price"]:,}（-{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#c0392b;">📉 [honeymew] 限时折扣</h2><p>{len(events)} 个SKU降价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [honeymew] 限时折扣\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（-{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)

def _notify_priceup(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📈 [honeymew] 回调: {e['product_name']} +{e['discount']}"
        title = f"[honeymew]回调:{e['product_name'][:15]} +{e['discount']}"
    else:
        subject = f"📈 [honeymew] {len(events)} 个SKU价格回调"
        title = f"[honeymew]{len(events)}个回调"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;">{e.get("compare_txt", "")}</td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">¥{e["new_price"]:,}（+{e["discount"]}）</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📈 [honeymew] 价格回调</h2><p>{len(events)} 个SKU涨价:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [honeymew] 价格回调\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- SKU: {e['sku']}\n- {e.get('compare_txt', '')}→ **¥{e['new_price']:,}**（+{e['discount']}）\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)

def _notify_soldout(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🚨 [honeymew] 卖空: {e['product_name']} - {e['sku']}"
        title = f"[honeymew]卖空:{e['product_name'][:15]}"
    else:
        subject = f"🚨 [honeymew] {len(events)} 个SKU卖空"
        title = f"[honeymew]{len(events)}个SKU卖空"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e74c3c;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e74c3c;">🚨 [honeymew] 商品卖空告警</h2><p>{len(events)} 个SKU卖空:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [honeymew] 卖空告警\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent

def _notify_restock(events):
    if len(events) == 1:
        e = events[0]
        subject = f"📦 [honeymew] 补货: {e['product_name']} - {e['sku']}"
        title = f"[honeymew]补货:{e['product_name'][:15]}"
    else:
        subject = f"📦 [honeymew] {len(events)} 个SKU补货"
        title = f"[honeymew]{len(events)}个SKU补货"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#27ae60;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#27ae60;">📦 [honeymew] 补货通知</h2><p>{len(events)} 个SKU已补货上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [honeymew] 补货通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- SKU: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    sent = send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
    return sent

def _notify_new(events):
    if len(events) == 1:
        e = events[0]
        subject = f"🆕 [honeymew] 上新: {e['product_name']} ({e['sku']})"
        title = f"[honeymew]上新:{e['product_name'][:15]}"
    else:
        subject = f"🆕 [honeymew] {len(events)} 个上新"
        title = f"[honeymew]{len(events)}个上新"
    rows = ""
    for e in events:
        img_html = f'<img src="{e["image"]}" style="max-width:120px;max-height:150px;border:1px solid #ddd;">' if e.get("image") else ""
        rows += f'<tr><td style="padding:8px;border:1px solid #ddd;">{img_html}</td><td style="padding:8px;border:1px solid #ddd;">{e["product_name"]}<br><span style="color:#999;font-size:12px;">{e.get("number", "")}</span></td><td style="padding:8px;border:1px solid #ddd;color:#e67e22;font-weight:bold;">{e["sku"]}</td><td style="padding:8px;border:1px solid #ddd;"><a href="{e["url"]}">查看</a></td></tr>'
    body = f'<html><body><h2 style="color:#e67e22;">🆕 [honeymew] 上新通知</h2><p>{len(events)} 个新商品上架:</p><table style="border-collapse:collapse;">{rows}</table></body></html>'
    desp = "### [honeymew] 上新通知\n\n"
    for e in events:
        desp += f"**{e['product_name']}**\n- 货号: {e.get('number', '无')}\n- 颜色: {e['sku']}\n- [查看商品]({e['url']})\n"
        if e.get("image"):
            desp += f"<img src=\"{e['image']}\" width=\"220\"><br>\n"
        desp += "\n"
    send_email(subject, body)
    send_wechat(title, desp)
    send_bark(title, desp)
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

def reconcile_removed_variants(prev,state,products,rendered,*,round_id,confirmed_styles):
    """Catalogue IDs identify the actual visible controls, not their inventory."""
    prior=prev.get("_variant_absence",{})
    counts_next={}
    events=[]
    styles={}
    catalog={}
    for p in products:
        code=str(p.get("root_product_number") or "").strip().upper()
        meta=root_identity(p)
        styles.setdefault(code,set()).add(meta.get("root_id"))
        if not meta:continue
        root=meta["root_id"]
        group=catalog.setdefault(root,{"code":code,"rows":{},"bad":False,"by_rid":{}})
        info=parse_record(p);rid=p.get("shortid")
        if not rid or not info["skus"]:
            group["bad"]=True;continue
        group["by_rid"][rid]=set()
        for label in info["skus"]:
            parts=label.split(" / ")
            key=honey_id(*parts) if len(parts)==2 else None
            if key is None or key in group["rows"]:
                group["bad"]=True;continue
            group["rows"][key]=(rid,label,info["sku_ids"].get(label))
            group["by_rid"][rid].add(key)
    histories={}
    for rid,old in prev.items():
        if rid.startswith("_") or not isinstance(old,dict):continue
        for field in ("variant_proof","variant_alias_conflicts"):
            if old.get(field) and rid in state:state[rid].setdefault(field,old[field])
        root=old.get("root_id")
        if root and old.get("variant_proof"):
            histories.setdefault(root,{})[rid]=old["variant_proof"]
            # A replaced root for the same style must never imply old option absence.
            styles.setdefault(old.get("style_code"),set()).add(root)
    blocked=CATALOG_ACCESS_RESTRICTED or any(re.search(r'HTTP\s+(?:401|403|429)|captcha|challenge|throttled',
                    str(x.get('issue','')),re.I) for x in rendered.values())
    if blocked:
        state['_variant_absence']={}
        return []
    for root,group in catalog.items():
        code=group["code"];actual=rendered.get(root,{})
        if (not code or code in confirmed_styles or styles.get(code)!={root}
                or group["bad"] or actual.get("root")!=root or actual.get("code")!=code
                or actual.get("page_state")!="LIVE" or not actual.get("absence_complete")):
            continue
        observed=actual.get("actual_rows",{})
        if not observed or any(v not in ("BUYABLE","SOLD_OUT","PREORDER","UPCOMING") for v in observed.values()):
            continue
        if not set(observed)<=set(group["rows"]):continue
        current={key:v=="SOLD_OUT" for key,v in observed.items()}
        root_history=histories.get(root,{})
        all_prior={k for proof in root_history.values() for k in proof}
        owners={}
        for rid,proof in root_history.items():
            for key in proof:owners.setdefault(key,set()).add(rid)
        # Establish history only from exact visible options and exact catalogue
        # label-to-RID association; no previous boolean is a history seed.
        for key in current:
            rid,label,ean=group["rows"][key]
            if rid not in state:continue
            record=state[rid]
            proof=dict(record.get("variant_proof",{}))
            proof[key]={"label":label,"ean":ean}
            record["variant_proof"]=proof
        for rid,proof in root_history.items():
            record=state.get(rid)
            if not isinstance(record,dict) or record.get("root_id")!=root:continue
            old_conflicts=set(prev.get(rid,{}).get("variant_alias_conflicts",[]))
            protected=old_conflicts-set(current)
            eligible={}
            for key,meta in proof.items():
                label=meta.get("label")
                if not label or owners.get(key)!={rid}:continue
                if key in current:continue
                color,size=key.split("\x1f",1)
                # If an existing colour RID was renamed, an exact EAN changed
                # spelling, or a new same-colour size may be a replacement,
                # preserve rather than claim disappearance. Keep conflict until
                # that exact original option is seen again.
                opposite=any(
                    newkey!=key and ((meta.get("ean") and meta["ean"]==ean) or
                       (cur_rid==rid and newkey.split("\x1f",1)[0]!=color) or
                       (newkey in current and newkey not in all_prior and
                        (newkey.split("\x1f",1)[0]==color or
                         not any(k.split("\x1f",1)[0]==color for k in current))))
                    for newkey,(cur_rid,_,ean) in group["rows"].items())
                if opposite:protected.add(key)
                if key not in protected:eligible[key]=label
            record["variant_alias_conflicts"]=sorted(protected)
            counts,removed=absent_rows(eligible,record.get("skus",{}),current,
                                    prior.get(rid,{}),round_id,healthy=True)
            if counts:counts_next[rid]=counts
            for key,label,runs in removed:
                record["skus"][label]=True
                events.append({"type":"SOLD_OUT","product_name":record.get("name",code),
                    "sku":label,"number":code,"url":record["root_url"],"image":"",
                    "time":datetime.now().isoformat(),"_absence_runs":runs,
                    "_record_id":rid})
    state["_variant_absence"]=counts_next
    return events


def flush_removed_outbox(state):
    queued=state.get("_variant_absence_outbox",[])
    if not queued:return
    try:delivered=notify_events(queued) or {}
    except Exception:
        logger.exception("单规格下架通知待重试")
        return
    if delivered.get("SOLD_OUT") is True:
        state["_variant_absence_outbox"]=[]
        save_state(state)


def invalidate_variant_round(state):
    state["_variant_absence"]={}
    invalidate_round(state,save_state)
    # Retry previous confirmed evidence; never create a notice from this failed round.
    flush_removed_outbox(state)


# ======================== 主逻辑 ========================
def main():
    if "--test-notify" in sys.argv:
        notify_events([
            {"type": "SOLD_OUT", "product_name": "【测试-卖空】", "sku": "シェルピンク / XSサイズ", "number": "NJJ0067C", "url": "https://mycolor.jp/honeymew/item/test", "image": "", "time": datetime.now().isoformat()},
            {"type": "RESTOCK", "product_name": "【测试-补货】", "sku": "ブラック / フリーサイズ", "number": "NJJ0067C", "url": "https://mycolor.jp/honeymew/item/test", "image": "", "time": datetime.now().isoformat()},
            {"type": "NEW", "product_name": "【测试-上新】", "sku": "シェルピンク", "number": "NJJ0067C", "url": "https://mycolor.jp/honeymew/item/test", "image": "", "time": datetime.now().isoformat()},
            {"type": "SALE", "product_name": "【测试-折扣】", "sku": "ホワイト / フリーサイズ", "number": "NJJ0067C", "url": "https://mycolor.jp/honeymew/item/test", "image": "", "new_price": 6853, "discount": "30%", "compare_txt": "¥9,790 →", "time": datetime.now().isoformat()},
        ])
        return

    # 目录只用于商品身份和价格；库存须实际渲染核验。
    global CATALOG_ACCESS_RESTRICTED
    CATALOG_ACCESS_RESTRICTED=False
    try:
        products = fetch_all_products()
    except Exception as e:
        logger.warning(f"获取商品列表失败: {e}，本轮跳过，保留旧状态")
        invalidate_variant_round(load_state())
        return
    if not products:
        logger.warning("未获取到商品列表，本轮跳过，保留旧状态")
        invalidate_variant_round(load_state())
        return

    prev = load_state()
    try:
        specs=make_render_specs(products,prev)
        if not specs:
            raise ValueError("no exact official product roots")
        rendered=scan_rendered(specs,workers=4,budget=690)
    except Exception as exc:
        logger.warning("真实买家页面扫描失败: %s；保持旧状态，不发库存通知",exc)
        invalidate_variant_round(prev)
        return
    known=sum(sum(s in ("BUYABLE","PREORDER","SOLD_OUT","UPCOMING") for s in p.get("rows",{}).values())
              for p in rendered.values() if p.get("page_state")=="LIVE")
    if not known and not any(p.get("page_state")=="DELISTED" for p in rendered.values()):
        logger.warning("本轮实际页面无明确证据，保留所有旧状态")
        invalidate_variant_round(prev)
        return
    logger.info("真实浏览器明确证据SKU=%s；未确认SKU原库存保持，不从目录接口回填",known)

    # 上新检测：维护一个独立的"已见过商品"集合
    seen_ids = set(prev.get("_seen_ids", []))
    # 双保险：如果 _seen_ids 为空，但 prev 里有旧商品，用旧商品 ID 初始化
    if not seen_ids:
        seen_ids = {k for k in prev.keys() if not k.startswith("_")}
        if seen_ids:
            logger.info(f"从旧状态恢复 {len(seen_ids)} 个已见商品")

    # 首次运行判断：没有任何商品的 SKU 状态 → 建基线，不发通知
    products_with_skus = len([k for k in prev.keys() if not k.startswith("_")])
    first_run = products_with_skus == 0
    if first_run:
        logger.info("首次运行：建立基线状态，本轮不发通知")
    else:
        logger.info(f"honeymew 监控启动: 本轮全量扫描 {len(products)} 条颜色记录 (已有状态 {products_with_skus} 条)")

    new_state = {}
    new_prices = {}
    events = []
    old_delisted = confirmed_keys(prev)
    live_codes = set()
    # Explicit buyer-page withdrawal beats stale catalog identity. Unknown
    # roots remain present for delist-candidate filtering (cannot imply absence).
    non_missing=[p for p in products if rendered.get(root_identity(p).get("root_id"),{}).get("page_state")!="DELISTED"]
    present_codes = {str(p.get("root_product_number") or "").strip().upper()
                     for p in non_missing if p.get("root_product_number")}
    present_ids = {p.get("shortid") for p in non_missing}

    for p in products:
        rid = p.get("shortid", "")
        if not rid:
            continue
        info = parse_record(p)
        if not info["skus"]:
            continue
        meta = root_identity(p)
        style_code = meta.get("style_code")
        evidence=rendered.get(meta.get("root_id"),{})
        if evidence.get("page_state")!="LIVE" or evidence.get("code")!=style_code:
            continue
        known_rendered={label:status for label,status in evidence.get("rows",{}).items() if label in info["skus"]
                        and status in ("BUYABLE","PREORDER","SOLD_OUT","UPCOMING")}
        if not known_rendered:
            continue
        if style_code:
            live_codes.add(style_code)
        verified=confirmed_stock(info,evidence)
        old_skus = prev.get(rid, {}).get("skus", {})
        if style_code in old_delisted:
            old_skus = {label: True for label in old_skus}
        new_state[rid] = {"name": info["name"], "skus": {**old_skus, **verified}, **meta}
        # Preserve verified metadata if this response temporarily lacks it.
        if not meta and prev.get(rid, {}).get("style_code"):
            for field in ("style_code", "root_id", "root_url"):
                new_state[rid][field] = prev[rid][field]
        new_prices[rid] = info.get("prices", {})

        recovering = style_code in old_delisted
        is_new = rid not in seen_ids and not recovering
        seen_ids.add(rid)

        # 首轮建基线：只记录状态，不做事件检测
        if first_run:
            continue

        if is_new:
            # ===== 上新（颜色级，SKU 字段显示颜色）=====
            first_sku = next(iter(info["skus"].keys()), "")
            sku_image = info["sku_images"].get(first_sku, "") or info["main_image"]
            events.append({"type": "NEW", "product_name": info["name"], "sku": info["color"] or first_sku, "number": info["number"], "url": info["url"], "image": sku_image, "time": datetime.now().isoformat()})
            logger.info(f"🆕 上新: {info['name']} ({info['color']})")
        else:
            # ===== 卖空/补货对比（颜色×尺码级）=====
            prev_skus = prev.get(rid, {}).get("skus", {})
            for sn, so in verified.items():
                was = True if recovering else prev_skus.get(sn)
                if type(was) is not bool:
                    # First conclusive observation establishes a baseline.
                    # Never infer that an unobserved previous size was available.
                    continue
                sku_image = info["sku_images"].get(sn, "") or info["main_image"]
                if so and not was:
                    events.append({"type": "SOLD_OUT", "_record_id": rid, "_previous_stock": was, "product_name": info["name"], "sku": sn, "number": info["number"], "url": info["url"], "image": sku_image, "time": datetime.now().isoformat()})
                    logger.info(f"🚨 卖空: {info['name']} - {sn}")
                elif not so and was:
                    events.append({"type": "RESTOCK", "_record_id": rid, "_previous_stock": was, "product_name": info["name"], "sku": sn, "number": info["number"], "url": info["url"], "image": sku_image, "time": datetime.now().isoformat()})
                    logger.info(f"📦 补货: {info['name']} - {sn}")

        # ===== 折扣检测（新商品本轮只记录价格，次轮起对比）=====
        if is_new:
            continue
        prev_prices = prev.get("_prices", {}).get(rid, {})
        for sn, new_price in info.get("prices", {}).items():
            old_price = prev_prices.get(sn, 0)
            if not old_price or new_price == old_price:
                continue
            if new_price > old_price:
                # ===== 价格回调检测（涨价 >=2% 触发）=====
                rise = round((new_price / old_price - 1) * 100)
                if rise < 2:   # 忽略 <2% 微调
                    continue
                sku_image = info["sku_images"].get(sn, "") or info["main_image"]
                events.append({"type": "PRICE_UP", "product_name": info["name"], "sku": sn, "number": info["number"], "url": info["url"], "image": sku_image, "new_price": new_price, "discount": f"{rise}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
                logger.info(f"📈 回调: {info['name']} - {sn} ¥{old_price:,}→¥{new_price:,}")
                continue
            discount = round((1 - new_price / old_price) * 100)
            if discount < 2:
                continue
            sku_image = info["sku_images"].get(sn, "") or info["main_image"]
            events.append({"type": "SALE", "product_name": info["name"], "sku": sn, "number": info["number"], "url": info["url"], "image": sku_image, "new_price": new_price, "discount": f"{discount}%", "compare_txt": f"¥{old_price:,} →", "time": datetime.now().isoformat()})
            logger.info(f"📉 折扣: {info['name']} - {sn} ¥{old_price:,}→¥{new_price:,}")

    logger.info(f"本轮扫描完成: {len(new_state)} 条颜色记录, {len(events)} 个变化")

    if first_run:
        logger.info(f"基线建立完成: {len(new_state)} 条颜色记录已记录，下一轮开始正常监控")
    elif events:
        delivered = notify_events(events) or {}
        # Failed ordinary stock email leaves only those exact SKU comparison
        # values unchanged, so the next conclusive rendered observation
        # retries the alert; UNKNOWN cannot consume or reverse it.
        for event in events:
            kind=event["type"]
            if kind not in ("SOLD_OUT","RESTOCK") or delivered.get(kind) is True:
                continue
            rid, label=event["_record_id"], event["sku"]
            new_state[rid]["skus"][label]=event["_previous_stock"]
            logger.warning("库存邮件未确认成功，保留待重试 SKU=%s",label)
    else:
        logger.info("本轮无变化")

    # 合并旧状态（保留异常记录和已下架商品的旧数据，防止误报）
    final_state = dict(prev)
    final_state.update(new_state)
    final_state["_seen_ids"] = sorted(seen_ids)
    final_state["_prices"] = {**prev.get("_prices", {}), **new_prices}
    if not first_run:
        migrate_missing_identity(prev, final_state, present_ids)
        candidates = delist_candidates(final_state, present_codes, present_ids)
        reconcile_delists(prev, final_state, live_keys=live_codes, candidates=candidates,
                          probe=lambda candidate:rendered_delist_probe(candidate,rendered), send_email=send_email, brand="honeymew",
                          logger=logger, max_probes=12)
        # A confirmed entire-style withdrawal invalidated every old color's stock.
        # When one color returns, keep other exact historical SKUs but make their
        # next appearance a restock, even after the style tombstone is cleared.
        for rid, old in list(final_state.items()):
            if (not rid.startswith("_") and rid not in new_state
                    and old.get("style_code") in (old_delisted & live_codes)):
                final_state[rid] = {**old, "skus": {label: True for label in old.get("skus", {})}}
    # New confirmed per-SKU removals are saved before the ordinary mail
    # channel is used; failures retry the durable queue, not new absence proof.
    if not first_run:
        removed=reconcile_removed_variants(prev,final_state,products,rendered,
                      round_id=formal_round(),confirmed_styles=old_delisted)
    else:
        removed=reconcile_removed_variants({},final_state,products,rendered,
                      round_id=formal_round(),confirmed_styles=set())
    final_state["_variant_absence_outbox"]=list(prev.get("_variant_absence_outbox",[]))+removed
    save_state(final_state)
    flush_removed_outbox(final_state)
    logger.info(f"状态已保存（已记录 {len(seen_ids)} 条）")

if __name__ == "__main__":
    main()
