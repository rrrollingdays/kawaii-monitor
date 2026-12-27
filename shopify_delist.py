"""Shopify Japan storefront withdrawal probes used by existing monitors.

The Ajax product endpoint is a product-specific route, unlike a list miss.
All five Japanese stores were checked: exact known handle => 200 + JSON
with id/variants; nonexistent exact handle => 404 text/javascript empty
body, backed by that brand's own HTML 404 message. 429/blank HTML/redirect/
generic error do not qualify. No requests to third-party services.
"""
import json
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit, unquote, quote
from urllib.request import urlopen

from delist_guard import reconcile, confirmed_keys

NOT_FOUND = {
    "andmary.co.jp": ("お探しのページが見つかりませんでした",),
    "www.darich.shop": ("ページが見つかりません",),
    "wego.jp": ("該当ページがございません",),
    "piumofficial.com": ("404 Error",),
    "bubblesclothing.jp": ("お探しのページが見つかりませんでした",),
}


def product_code(key, collapse_suffix=False):
    """Matches the existing monitors' original item-code convention."""
    value = unquote(str(key).rstrip("/").rsplit("/", 1)[-1])
    if collapse_suffix:
        value = re.sub(r"-copy$|-1$|-2$", "", value)
    return value


def _exact_url(url):
    p = urlsplit(url)
    if (p.scheme != "https" or p.hostname not in NOT_FOUND or p.netloc != p.hostname
            or p.query or p.fragment or not re.fullmatch(r"/products/[^/]+/?", p.path)):
        return None
    handle = unquote(p.path.rstrip("/").rsplit("/", 1)[-1])
    if not handle or "/" in handle or handle in {".", ".."}:
        return None
    return "https://" + p.hostname + "/products/" + quote(handle, safe="-_"), handle


def _read(url):
    # Live-store evidence was obtained with an ordinary direct request.
    # Do not retry a 429: it is neither a missing item nor a confirmation.
    try:
        res = urlopen(url, timeout=12)
    except HTTPError as exc:
        res = exc
    except Exception:
        return None
    try:
        with res:
            status = res.getcode()
            final = res.geturl()
            ctype = res.headers.get("Content-Type", "").lower()
            # HTML can be sizeable; bound the read while including its title
            # and localized 404 content on all the current Japanese themes.
            data = res.read(2_000_001)
        if final != url or len(data) > 2_000_000:
            return None
        return status, ctype, data
    except Exception:
        return None


def _probe_url(url):
    parsed = _exact_url(url)
    if parsed is None:
        return "UNKNOWN"
    url, handle = parsed
    ajax = _read(url + ".js")
    if ajax is None:
        return "UNKNOWN"
    status, ctype, raw = ajax
    if status == 200:
        try:
            item = json.loads(raw)
            if (isinstance(item, dict) and item.get("id")
                    and item.get("handle") == handle
                    and isinstance(item.get("variants"), list) and item["variants"]):
                return "LIVE"
        except (ValueError, TypeError):
            pass
        return "UNKNOWN"
    if status != 404 or "text/javascript" not in ctype or raw.strip():
        return "UNKNOWN"
    # Require a separate storefront page returning its actual localized
    # 404 theme, not a proxy/captcha HTML page or Shopify route redirect.
    time.sleep(0.8)
    html = _read(url)
    if html is None or html[0] != 404 or "text/html" not in html[1]:
        return "UNKNOWN"
    page = html[2].decode("utf-8", errors="replace")
    title = re.search(r"<title\b[^>]*>\s*404 Not Found\b[^<]*</title>", page, re.I)
    marker = any(m.casefold() in page.casefold() for m in NOT_FOUND[urlsplit(url).hostname])
    if title and marker:
        return "DELISTED"
    return "UNKNOWN"


def probe_product(candidate):
    # Two historic aliases can point to the same style code. Confirm every
    # known exact route, never clear the style just because one alias is gone.
    results = []
    for url in candidate.get("urls", [candidate["url"]]):
        if results:
            time.sleep(0.8)
        result = _probe_url(url)
        if result == "LIVE":
            return "LIVE"
        if result != "DELISTED":
            return "UNKNOWN"
        results.append(result)
    return "DELISTED" if results else "UNKNOWN"


def is_catalog_complete(products):
    handles = [p.get("handle") for p in products if isinstance(p, dict)]
    return bool(products) and len(handles) == len(products) and all(
        isinstance(h, str) and h for h in handles) and len(set(handles)) == len(handles)


def reconcile_shopify(previous, final, *, current, catalog_keys, catalog_complete,
                      key_to_url, collapse_suffix, buyable, brand, logger, send_email):
    code_of = lambda key: product_code(key, collapse_suffix)
    current_codes = {code_of(key) for key in current}
    listed_codes = {code_of(key) for key in catalog_keys}
    prior_groups = {}
    for key, old in previous.items():
        if (key.startswith("_") or not isinstance(old, dict)
                or not isinstance(old.get("skus"), dict) or not old["skus"]):
            continue
        code = code_of(key)
        if not code or code in listed_codes:
            continue
        prior_groups.setdefault(code, []).append((key, old))
    candidates = {}
    if catalog_complete:
        for code, old_group in prior_groups.items():
            if not any(any(value is buyable for value in old["skus"].values())
                       for _, old in old_group):
                continue
            urls = []
            labels = []
            valid = True
            for key, old in old_group:
                parsed = _exact_url(key_to_url(key))
                if parsed is None:
                    valid = False
                    break
                if parsed[0] not in urls:
                    urls.append(parsed[0])
                labels.extend(old["skus"])
            if valid and urls:
                candidates[code] = {"code": code, "name": old_group[0][1].get("name", code),
                                    "url": urls[0], "urls": urls, "skus": labels}
    elif prior_groups:
        logger.info("目录未完整读取，本轮不确认下架；保留所有旧商品")
    return reconcile(previous, final, live_keys=current_codes, candidates=candidates,
                     probe=probe_product, send_email=send_email, brand=brand, logger=logger,
                     max_probes=12)
