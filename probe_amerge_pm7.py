#!/usr/bin/env python3
"""验证同品番不同gID的详情页是否返回相同库存组"""
import requests, re, hashlib
HEAD={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36","Accept-Language":"ja,en;q=0.9"}
BASE="https://onlinestore.pandm.co.jp"
def log(*a): print(*a, flush=True)
def stocks_of(h):
    d={}
    for m in re.finditer(r'<input[^>]*id="v_stock_msg_([^"]+)"[^>]*value="([^"]*)"',h): d[m.group(1)]=m.group(2)
    for m in re.finditer(r'<input[^>]*value="([^"]*)"[^>]*id="v_stock_msg_([^"]+)"',h):
        if m.group(2) not in d: d[m.group(2)]=m.group(1)
    return d

def main():
    s=requests.Session(); s.headers.update(HEAD); s.get(BASE+"/shop/brand/amerge",timeout=40)
    # 同一商品 giselle lace ribbon tops 的三个变体 gID
    gids=["g2706501030010902","g2706501030010602","g2706501030012002"]
    for gid in gids:
        r=s.get(f"{BASE}/shop/g/{gid}/",timeout=40)
        h=r.text
        st=stocks_of(h)
        title=re.search(r'<title[^>]*>(.*?)</title>',h,re.S)
        log(f"{gid}: HTTP {r.status_code} size={len(h)} title={title.group(1).strip()[:50] if title else '?'}")
        log(f"  stocks: {st}")
        log(f"  html_md5: {hashlib.md5(h.encode()).hexdigest()[:12]}")
    # 检查列表页里这三个gID是否都出现
    h=s.get(BASE+"/shop/goods/search.aspx?brand=amerge&search=x",timeout=40).text
    for gid in gids:
        log(f"  list has {gid}: {gid in h}")

if __name__=="__main__": main()
