#!/usr/bin/env python3
"""确认 gID与库存值映射 + 售罄商品列表页表现"""
import requests, re
HEAD={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36","Accept-Language":"ja,en;q=0.9"}
BASE="https://onlinestore.pandm.co.jp"
def log(*a): print(*a, flush=True)

def main():
    s=requests.Session(); s.headers.update(HEAD)
    s.get(BASE+"/shop/brand/amerge", timeout=40)

    # 1. 详情页变体区块完整 HTML
    gid="g2706501030010902"
    h=s.get(f"{BASE}/shop/g/{gid}/", timeout=40).text
    # 找 variation 区块
    m=re.search(r'(<div[^>]*variation[^>]*>.*?)(?:カートに入れる</button>)', h, re.S)
    # 直接 dump variation_cart_button 附近 - 每个按钮上下文
    log("=== VARIATION BUTTON contexts (with stock msg) ===")
    for i,m in enumerate(re.finditer(r'variation_cart_button_(\d+)', h)):
        code=m.group(1)
        seg=h[max(0,m.start()-600):m.start()+200]
        # 该按钮附近的库存文本
        stocks=re.findall(r'(在庫あり|在庫なし|残り\s*\d+\s*個)', seg)
        varname=re.findall(r'data-dispstock-varaiton-name\d?="([^"]*)"', seg)
        log(f"  [{i}] code={code} stocks={stocks} varnames={varname}")
        if i>=12: break

    log("\n=== v_stock_msg inputs (id -> value) ===")
    for m in re.finditer(r'<input[^>]*id="v_stock_msg_([^"]+)"[^>]*value="([^"]*)"', h):
        log(f"  {m.group(1)} -> {m.group(2)}")
    for m in re.finditer(r'<input[^>]*value="([^"]*)"[^>]*id="v_stock_msg_([^"]+)"', h):
        log(f"  {m.group(2)} -> {m.group(1)}")

    log("\n=== raw variation-size-with-cart block ===")
    m=re.search(r'variation-size-with-cart(.{0,4000})', h, re.S)
    if m: log(m.group(0)[:4000].replace('\n',' ')[:4000])

    # 2. 售罄商品在列表页表现：找一个含在庫なし的 gID
    log("\n=== SOLD-OUT item in list page ===")
    # g2606247890223702 had 在庫なし in pm5
    for testgid in ["g2606247890223702","g2606241030182002"]:
        r=s.get(f"{BASE}/shop/goods/search.aspx?brand=amerge&search=x", timeout=40)
        # 在列表页找这个 gID 的卡片
        m=re.search(rf'<a href="/shop/g/{testgid}/".{{0,2000}}', r.text, re.S)
        if m:
            seg=m.group(0)
            icon=re.sub(r'<[^>]+>',' ',seg)
            icon=re.sub(r'\s+',' ',icon).strip()
            log(f"  {testgid} in list: {icon[:300]}")
        else:
            log(f"  {testgid} NOT in list page")

if __name__=="__main__":
    main()
