import unittest, logging, sys, types
from unittest.mock import patch
from delist_guard import reconcile, confirmed_keys, invalidate_round

class GuardTests(unittest.TestCase):
    def setUp(self):
        self.log=logging.getLogger("test")
        self.c={"A":{"code":"A","name":"x&<", "url":"https://example.jp/products/a","skus":["白 / F","黒 / M"]}}
        self.state={}
        self.mail=[]
    def step(self,result="DELISTED",live=(),deliver=True,candidates=None):
        final={}
        def send(subject,body):
            self.mail.append((subject,body))
            return deliver
        r=reconcile(self.state,final,live_keys=set(live),candidates=self.c if candidates is None else candidates,
                    probe=lambda x:result,send_email=send,brand="test",logger=self.log)
        self.state=final
        return r
    def test_requires_three_confirmations(self):
        for _ in range(2): self.assertFalse(self.step()["new"])
        self.assertEqual(self.step()["new"],["A"])
        self.assertEqual(self.step()["new"],[])
        self.assertEqual(len(self.mail),1)
        self.assertIn("日本官网整款下架",self.mail[0][0])
        self.assertIn("DELISTED",self.mail[0][1])
        self.assertIn("白 / F",self.mail[0][1])
        self.assertIn("x&amp;&lt;",self.mail[0][1])
        self.assertEqual(confirmed_keys(self.state),{"A"})
    def test_transient_and_partial_catalog_never_count(self):
        self.step()
        for _ in range(5): self.step("UNKNOWN")
        self.step()
        self.step(candidates={})
        self.step()
        self.assertFalse(self.mail)
        self.step("LIVE")
        self.assertFalse(self.mail)
    def test_pending_retry_and_recovered(self):
        self.step();self.step()
        self.step(deliver=False)
        self.assertEqual(confirmed_keys(self.state),{"A"})
        self.assertEqual(self.step("UNKNOWN")["pending"],["A"])
        self.assertEqual(len(self.mail),1)
        self.step()
        self.assertEqual(len(self.mail),2)
        self.assertFalse(self.step()["pending"])
        self.assertEqual(self.step(live={"A"})["recovered"],["A"])
        self.assertFalse(confirmed_keys(self.state))
    def test_recovery_before_mail(self):
        self.step(); self.step(); self.step(deliver=False)
        self.step(live={"A"})
        self.assertFalse(self.step("LIVE")["pending"])
        self.assertEqual(len(self.mail),1)
    def test_failed_catalog_resets_only_unconfirmed(self):
        self.step(); self.step()
        self.state["old"]={"skus":{"A":True},"price":123}
        saved=[]
        self.assertTrue(invalidate_round(self.state,saved.append))
        self.assertEqual(saved[0]["old"],self.state["old"])
        self.state=saved[0]
        self.step()
        self.assertFalse(self.mail)
    def test_legacy_fails_not_evidence(self):
        self.state={"_fail_count":{"A":900}}
        self.step(); self.step()
        self.assertFalse(self.mail)
        self.step()
        self.assertEqual(len(self.mail),1)
    def test_rotates_bound(self):
        self.c={str(i): dict(self.c["A"],code=str(i)) for i in range(40)}
        visited=set()
        for _ in range(4):
            final={}
            result=reconcile(self.state,final,live_keys=set(),candidates=self.c,
                probe=lambda x:"UNKNOWN",send_email=lambda *a:False,brand="test",logger=self.log,max_probes=12)
            self.assertLessEqual(len(result["checked"]),12)
            visited.update(result["checked"])
            self.state=final
        self.assertEqual(len(visited),40)

class OliveEntryTests(unittest.TestCase):
    def test_normal_main_delist_and_revival(self):
        import olive_monitor as mod
        info={"name":"real","url":"https://www.palcloset.jp/display/item/X/","image":""}
        sku={"1":{"variant":"黒","size":"FREE","state":"OK"}}
        old=dict(info,skus=sku)
        # Current listing includes 10 healthy products, original X omitted.
        listed={str(i):dict(info) for i in range(10)}
        state={"_goods":{"X":old}, "_seen_goods":["X"],"_prices":{"X":1000},"_fail_count":{"X":99}}
        sent=[];events=[]
        mode=["UNKNOWN"]
        def fetch(gid):
            if gid=="X":
                if mode[0]=="LIVE": return sku,1000,True
                return None,0,mode[0] if mode[0]=="DELISTED" else False
            return sku,1000,True
        def save(new):
            state.clear();state.update(new)
        with patch.multiple(mod, fetch_list_goods=lambda:listed,fetch_item_state=fetch,load_state=lambda:dict(state),
            save_state=save,send_email=lambda subject,body:sent.append(subject) or True, notify_events=lambda e:events.extend(e)):
            with patch.object(mod.time,"sleep",lambda *a:None),patch.object(sys,"argv",["olive_monitor.py"]):
                for _ in range(3): mod.main()
                self.assertIn("X",state["_goods"])
                self.assertFalse(sent)
                mode[0]="DELISTED"
                for _ in range(3): mod.main()
                self.assertEqual(len(sent),1)
                self.assertIn("X",confirmed_keys(state))
                self.assertEqual(state["_prices"]["X"],1000)
                self.assertIn("X",state["_seen_goods"])
                mode[0]="LIVE";listed["X"]=info
                events.clear();mod.main()
                self.assertTrue(any(x["type"]=="RESTOCK" and x["number"]=="X" for x in events))
                self.assertFalse(any(x["type"]=="NEW" and x["number"]=="X" for x in events))
                self.assertNotIn("X",confirmed_keys(state))

    def test_palsite_marker_requires_explicit_text_and_exact_url(self):
        import olive_monitor as mod
        url="https://www.palcloset.jp/display/item/OAA1062309A0270/"
        marker="この商品は売り切れなどの理由により表示しておりません。"
        self.assertTrue(mod.explicit_unavailable("<p>"+marker+"</p>"))
        self.assertFalse(mod.explicit_unavailable("<script>"+marker+"</script>"))
        self.assertFalse(mod.explicit_unavailable("404 Not Found"))
        self.assertTrue(mod.same_japan_item(url,url+"?b=olivedesolive"))
        self.assertFalse(mod.same_japan_item(url,"https://www.palcloset.jp/"))
        with patch.object(mod,"fetch_url_with_retry",lambda url: "<p>"+marker+"</p>"):
            self.assertEqual(mod.fetch_item_state("X"),(None,0,"DELISTED"))

if __name__=="__main__": unittest.main()
