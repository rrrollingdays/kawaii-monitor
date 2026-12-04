#!/usr/bin/env python3
"""用浏览器渲染 amerge.base.shop，抓商品接口和库存数据"""
import asyncio, re
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=['--no-sandbox','--disable-blink-features=AutomationControlled'])
        ctx = await browser.new_context(locale='ja-JP', user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
        page = await ctx.new_page()
        apis=[]
        async def on_resp(resp):
            u=resp.url; rt=resp.request.resource_type
            if rt in ('xhr','fetch') and 'google' not in u and 'doubleclick' not in u:
                try: body=await resp.text()
                except: body=''
                apis.append((resp.status, rt, u, body[:1500]))
        page.on('response', on_resp)
        print('GOTO...', flush=True)
        try:
            await page.goto('https://amerge.base.shop/items/all', wait_until='domcontentloaded', timeout=60000)
        except Exception as e:
            print('goto warn', str(e)[:120], flush=True)
        # wait for items
        for i in range(12):
            await page.wait_for_timeout(3000)
            n = await page.eval_on_selector_all('a[href*="/items/"]','e=>e.length')
            print(f'  t={3*(i+1)}s itemlinks={n}', flush=True)
            if n > 0: break
        html = await page.content()
        print('rendered size', len(html), flush=True)
        # item links
        links = await page.eval_on_selector_all('a[href*="/items/"]', '''els => els.map(e=>({
            href: e.getAttribute('href'),
            text: (e.innerText||'').replace(/\\n/g,' | ').slice(0,120)
        }))''')
        print('=== ITEM LINKS', len(links), '===', flush=True)
        for l in links[:30]: print(' ', l['href'], '::', l['text'][:80], flush=True)
        # sold out markers
        so = await page.eval_on_selector_all('[class*="sold"], [class*="soldout"], [class*="out"]', 'els=>els.slice(0,20).map(e=>e.className)')
        print('=== SOLD markers ===', so, flush=True)
        print('=== APIs ===', flush=True)
        seen=set()
        for st,rt,u,body in apis:
            key=u.split('?')[0]
            if key in seen: continue
            seen.add(key)
            print(st, rt, u[:180], flush=True)
            if body: print('   BODY:', body[:600].replace('\n',' '), flush=True)
        await browser.close()

asyncio.run(main())
