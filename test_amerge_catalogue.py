"""Offline official catalogue pagination / exact route safety regression."""
import unittest
from unittest.mock import patch
import amerge_pm_monitor as m

def route(i,branded=False):
    gid=f"g{i:016d}"
    return ("/shop/amerge/g/" if branded else "/shop/g/")+gid+"/"

def item(i,branded=False):
    u=route(i,branded)
    return (f'<dl class="block-goods-detail-j--goods"><dt><a href="{u}" class="js-enhanced-ecommerce-image">image</a></dt>'
            f'<dd><div class="block-goods-detail-j--goods-brand">amerge.</div>'
            f'<a href="{u}" data-brand="amerge.(amerge)" class="js-enhanced-ecommerce-goods-name">item</a></dd></dl>')

def pager(loc,page,n):
    first=(page-1)*40+1;last=min(n,page*40)
    nxt=""
    if last<n:
        link=lambda p:f'/shop/goods/search.aspx?brand=amerge&amp;p={p}&amp;search=x&amp;ps=40'
        nxt=(f'<li class="pager-next"><a rel="next" href="{link(page+1)}">次</a></li>'
             f'<li class="pager-last"><a href="{link((n+39)//40)}">最後</a></li>')
    return (f'<div class="block-goods-list--pager-{loc}"><div class="pager-total">{n}件</div>'
            f'<div class="pager-scope">{first}～{last}件表示</div><ul><li class="pager-current">{page}</li>{nxt}</ul></div>')

def page(p,n=41):
    rows="".join(item(i,i%2==0) for i in range((p-1)*40+1,min(n,p*40)+1))
    return (f'<html><body><div class="block-goods-list--sale-items" id="block_list_personalize">'
            f'{pager("top",p,n)}<ul class="block-goods-detail-j--items">{rows}</ul>{pager("bottom",p,n)}</div></body></html>')

class Catalogue(unittest.TestCase):
    def collect(self,pages):
        # No real requests; a repeated/empty last response simulates ordinary site behavior.
        with patch.object(m,"fetch_html",side_effect=lambda url:pages[min(int(url.split("=")[-1])-1,len(pages)-1)]) as fetch,patch.object(m.time,"sleep"):
            out=m.discover_gids()
            return out,m.SKU_ABSENCE_CATALOGUE_COMPLETE,fetch.call_count
    def test_terminal_proof_with_both_exact_routes(self):
        out,ok,calls=self.collect([page(1),page(2)])
        self.assertTrue(ok);self.assertEqual(len(out),41);self.assertEqual(calls,2)
        self.assertEqual(out["g0000000000000002"]["buyer_url"],m.BASE+route(2,True))
        self.assertEqual(m.detail_url("g0000000000000002",out["g0000000000000002"]),m.BASE+route(2,True))
        self.assertEqual(m.detail_url("g0000000000000002",{"buyer_url":"https://example.com"+route(2,True)}),m.BASE+route(2,False))
        self.assertEqual(m.include_historical_routes(out,{}).keys(),set(out)|set(m.HISTORICAL_ROUTES))
    def test_conflicting_total_or_scope(self):
        for bad in (page(2).replace("41件</div>","42件</div>",1),
                    page(2).replace("41～41件表示","40～41件表示",1),
                    page(2).replace("pager-current\">2","pager-current\">1",1)):
            with self.subTest():
                self.assertFalse(self.collect([page(1),bad])[1])
    def test_duplicate_or_repeated_page_is_not_complete(self):
        self.assertFalse(self.collect([page(1),page(1)])[1])
        self.assertFalse(self.collect([page(1),page(2).replace(route(41),route(1))])[1])
    def test_missing_hidden_or_wrong_brand_product_not_complete(self):
        for bad in (page(2).replace(item(41),""),
                    page(2).replace('<dl class="block-goods-detail-j--goods">','<dl hidden class="block-goods-detail-j--goods">'),
                    page(2).replace("amerge.(amerge)","another"),
                    page(2).replace(route(41),"/shop/another/g/g0000000000000041/"),
                    page(2).replace("</html>","")):
            with self.subTest():
                self.assertFalse(self.collect([page(1),bad])[1])
    def test_next_on_terminal_and_missing_next_before_terminal(self):
        extra='<li class="pager-next"><a rel="next" href="/shop/goods/search.aspx?brand=amerge&amp;p=3&amp;search=x&amp;ps=40">次</a></li>'
        self.assertFalse(self.collect([page(1),page(2).replace("</ul>",extra+"</ul>",1)])[1])
        self.assertFalse(self.collect([page(1).replace('class="pager-next"','class="wrong"'),page(2)])[1])
    def test_transport_failure_and_cap_never_complete(self):
        with patch.object(m,"fetch_html",side_effect=[page(1),RuntimeError("network failed")]),patch.object(m.time,"sleep"):
            with self.assertRaises(RuntimeError):m.discover_gids()
            self.assertFalse(m.SKU_ABSENCE_CATALOGUE_COMPLETE)
        with patch.object(m,"MAX_PAGES",1):
            self.assertFalse(self.collect([page(1)])[1])

if __name__=="__main__":unittest.main()
