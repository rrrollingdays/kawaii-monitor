#!/usr/bin/env python3
import asyncio, re
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=['--no-sandbox'])
        ctx = await browser.new_context(locale='ja-JP', user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
        page = await ctx.new_page()
        await page.goto('https://amerge.base.shop/items/all', wait_until='domcontentloaded', timeout=60000)
        await page.wait_for_timeout(15000)
        html = await page.content()
        open('/tmp/amerge_full_rendered.html','w').write(html)
        print('rendered size', len(html), flush=True)
        # gather all hrefs with their class
        data = await page.eval_on_selector_all('a', '''els => els.map(e=>({
            h: e.getAttribute('href'), 
            c: (e.className||'').slice(0,60),
            t: (e.innerText||'').replace(/\\n/g,' ').slice(0,50)
        })).filter(x=>x.h && (x.h.includes('item')||x.h.includes('detail')||x.h.includes('/i/')))''')
        print('=== candidate links', len(data), '===', flush=True)
        for d in data[:40]: print(' ', d, flush=True)
        # check items-grid
        grids = await page.eval_on_selector_all('[class*="items-grid"]', 'els=>els.slice(0,5).map(e=>({cls:e.className,html:e.outerHTML.slice(0,500)}))')
        print('=== item grid samples ===', flush=True)
        for g in grids: print(' ',g['cls'],'::',g['html'][:400], flush=True)
        # search text content for product names / prices
        txt = await page.eval_on_selector('body','e=>e.innerText')
        print('=== BODY TEXT SAMPLE ===', flush=True)
        print(txt[:1500], flush=True)
        await browser.close()

asyncio.run(main())
