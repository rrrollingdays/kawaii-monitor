"""Brand-verified Japanese HTML delist evidence; never use an HTTP status alone."""
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urlsplit
import html
import re
import time


def fetch_evidence(url, headers, timeout=12):
    try:
        try:
            response = urlopen(Request(url, headers=headers), timeout=timeout)
        except HTTPError as error:
            response = error
        with response:
            status = response.code
            final = response.geturl()
            raw = response.read()
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError:
            body = raw.decode("cp932", errors="replace")
        return status, final, body
    except Exception:
        return None, "", ""
    finally:
        time.sleep(0.5)


def same_route(requested, final):
    a, b = urlsplit(requested), urlsplit(final)
    return (a.scheme == b.scheme == "https" and a.hostname == b.hostname
            and a.path.rstrip("/") == b.path.rstrip("/"))


def texts(body):
    # All markers are official error headings, not generic HTTP failures.
    body = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)\s*>", "", body,
                  flags=re.I | re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def evidence_kind(brand, url, status, final, body):
    if not same_route(url, final):
        return "UNKNOWN"
    title_match = re.search(r"<title\b[^>]*>(.*?)</title\s*>", body, re.I | re.S)
    title = texts(title_match[1]) if title_match else ""
    text = texts(body)
    if brand == "lizlisa":
        if (status == 404 and title == "PageNotFound" and
                "ページが見つかりません。" in text):
            return "DELISTED"
    elif brand == "grl":
        if (status == 404 and "グレイル(GRL)" in title and "エラー" in title
                and "商品が存在しません" in text
                and "お探しの商品は存在しません" in text
                and "商品の取り扱いが終了している" in text):
            return "DELISTED"
    elif brand == "amerge":
        if (status == 404 and "PMbox" in title and
                "ご指定の商品は販売終了か、ただ今お取扱いできない商品です。" in text):
            return "DELISTED"
    elif brand == "evelyn":
        if (status == 200 and "Not Found" in title and "evelyn" in title
                and "ご指定の商品が見つかりませんでした。" in text
                and "削除されてしまった可能性" in text):
            return "DELISTED"
    return "UNKNOWN"
