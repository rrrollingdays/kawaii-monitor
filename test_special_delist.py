import io
import json
import sys
import unittest
from copy import deepcopy
from unittest.mock import patch, Mock
from urllib.error import HTTPError

import honeymew_monitor as honey
import rosemuse_monitor as rose
import chalmiere_monitor as chal
from delist_guard import confirmed_keys


HROOT = "70ec62d0-cde2-4548-8617-da9ced8fa287"
HCOLOR = "49fe898f-0cbc-4515-8f35-c322c8ffa9d3"
HCOLOR2 = "553e470d-f27c-47eb-8c75-08465bb6fd15"
OTHERROOT = "11111111-2222-4333-8444-555555555555"
OTHERCOLOR = "11111111-2222-4333-8444-666666666666"


def honey_row(rid, root, code, color, stock=5):
    return {"shortid": rid, "product_name": code + " top",
            "root_product_number": code, "color_japanese": color,
            "belonging_to": [{"shortid": root, "product_number": code}],
            "sku": json.dumps([{"tags": [{"label": "F"}], "web_stock_quantity": stock, "sell_price": 5000}])}


def honey_old(row):
    info = honey.parse_record(row)
    return {"name": info["name"], "skus": info["skus"], **honey.root_identity(row)}


def rose_row(pid, code, stock=True):
    return {"id": int(pid), "sku": code, "name": code + " top", "type": "simple",
            "is_in_stock": stock, "prices": {"price": "5000", "regular_price":"5000"}}


def chal_item(code, stock=True):
    return {"name": code, "url": "https://shop.axesfemme.com/Chalmiere/brandproduct/chalmiere/0/"+code+"/",
            "variants": {code+"123": {"label": "黒 / M", "buyable":stock, "image":""}},
            "price":5000, "compare":0}


class EntryTests(unittest.TestCase):
    def run_main(self, module, discover_name, products, prior, probe_value, mail=True):
        saved, events, messages = [], [], []
        def send(subject, body):
            messages.append((subject, body))
            return mail
        with patch.object(sys, "argv", [module.__name__]), \
             patch.object(module, discover_name, return_value=products), \
             patch.object(module, "load_state", return_value=deepcopy(prior)), \
             patch.object(module, "save_state", side_effect=lambda s: saved.append(deepcopy(s))), \
             patch.object(module, "notify_events", side_effect=lambda ev: events.extend(ev)), \
             patch.object(module, "probe_delist", return_value=probe_value) as probe, \
             patch.object(module, "send_email", side_effect=send):
            if module is rose:
                with patch.object(rose, "discover_variations", return_value={}):
                    module.main()
            else:
                module.main()
        self.assertEqual(len(saved), 1)
        return saved[0], events, messages, probe.call_count

    def test_honey_three_rounds_retry_partial_revival(self):
        a = honey_row(HCOLOR,HROOT,"NJJ0067C","ピンク")
        b = honey_row(HCOLOR2,HROOT,"NJJ0067C","黒")
        other = honey_row(OTHERCOLOR,OTHERROOT,"OTHER","白")
        prev = {HCOLOR:honey_old(a), HCOLOR2:honey_old(b), OTHERCOLOR:honey_old(other),
                "_seen_ids":[HCOLOR,HCOLOR2,OTHERCOLOR]}
        prev, events, mail, calls = self.run_main(honey,"fetch_all_products",[b,other],prev,"DELISTED")
        self.assertEqual(calls,0)
        for idx in range(3):
            prev, events, mail, calls = self.run_main(honey,"fetch_all_products",[other],prev,"DELISTED",mail=False)
            self.assertEqual(calls,1)
            self.assertEqual(len(mail), int(idx==2))
        self.assertIn("NJJ0067C",confirmed_keys(prev))
        self.assertIn(HCOLOR,prev)
        self.assertIn("黒 / F",prev[HCOLOR2]["skus"])
        self.assertIn("ピンク / F",mail[0][1])
        prev, _, mail, _ = self.run_main(honey,"fetch_all_products",[other],prev,"DELISTED",mail=True)
        self.assertEqual(len(mail),1)
        prev, _, mail, _ = self.run_main(honey,"fetch_all_products",[other],prev,"DELISTED")
        self.assertEqual(mail, [])
        prev, events, mail, _ = self.run_main(honey,"fetch_all_products",[other,a],prev,"LIVE")
        self.assertEqual([e["type"] for e in events],["RESTOCK"])
        self.assertNotIn("NJJ0067C",confirmed_keys(prev))
        self.assertTrue(prev[HCOLOR2]["skus"]["黒 / F"])
        prev, events, _, _ = self.run_main(honey,"fetch_all_products",[other,a,b],prev,"LIVE")
        self.assertEqual([e["type"] for e in events],["RESTOCK"])

    def test_honey_legacy_state_no_guess_and_migrate(self):
        a=honey_row(HCOLOR,HROOT,"NJJ0067C","ピンク")
        other=honey_row(OTHERCOLOR,OTHERROOT,"OTHER","白")
        prev={HCOLOR:{"name":"legacy","skus":{"ピンク / F":False}}, "_seen_ids":[HCOLOR]}
        with patch.object(honey,"exact_product_record", return_value=("DELISTED",{})):
            saved, _, mail, calls=self.run_main(honey,"fetch_all_products",[other],prev,"DELISTED")
        self.assertEqual(calls,0)
        self.assertEqual(mail,[])
        self.assertNotIn("style_code",saved[HCOLOR])
        with patch.object(honey,"exact_product_record", return_value=("LIVE",a)):
            saved, _, _, calls=self.run_main(honey,"fetch_all_products",[other],saved,"DELISTED")
        self.assertEqual(saved[HCOLOR]["style_code"],"NJJ0067C")
        self.assertEqual(calls,1)

    def test_honey_pagination_invalid(self):
        row=honey_row(HCOLOR,HROOT,"NJJ0067C","ピンク")
        data={"success":True,"statuscode":200,"system_status":"normal","data":[row],"total":2}
        with patch.object(honey,"fetch_json",return_value=data):
            self.assertRaises(ValueError,honey.fetch_all_products)
            with patch.object(honey,"load_state",return_value={}), patch.object(honey,"save_state") as save, patch.object(honey,"probe_delist") as probe:
                honey.main()
                save.assert_not_called()
                probe.assert_not_called()

    def test_rose_duplicate_and_three_unknown(self):
        a=rose_row("123","RM123")
        b=rose_row("124","RM123")
        other=rose_row("999","RM999")
        prev={"123":rose.parse_product(a),"124":rose.parse_product(b),"999":rose.parse_product(other),"_seen":["123","124","999"]}
        prev,_,mail,calls=self.run_main(rose,"discover_products",[b,other],prev,"DELISTED")
        self.assertEqual(calls,0)
        for _ in range(3):
            prev,_,mail,calls=self.run_main(rose,"discover_products",[other],prev,"UNKNOWN")
            self.assertEqual(calls,1)
            self.assertEqual(mail,[])
        for i in range(3):
            prev,_,mail,calls=self.run_main(rose,"discover_products",[other],prev,"DELISTED")
            self.assertEqual(len(mail),int(i==2))
        self.assertIn("RM123", confirmed_keys(prev))
        self.assertEqual(set(prev["123"]),set(rose.parse_product(a)))
        # A replacement product ID with the same code is a recovery, not an up-new.
        replacement=rose_row("125","RM123")
        prev,events,mail,_=self.run_main(rose,"discover_products",[other,replacement],prev,"LIVE")
        self.assertEqual([e["type"] for e in events],["RESTOCK"])
        self.assertFalse(prev["123"]["in_stock"])

    def test_rose_pagination(self):
        with patch.object(rose,"fetch_catalog_page",return_value=([rose_row("123","RM123")],101,2)):
            self.assertRaises(ValueError,rose.discover_products)
            with patch.object(rose,"load_state",return_value={}), patch.object(rose,"save_state") as save, patch.object(rose,"probe_delist") as probe:
                rose.main()
                save.assert_not_called()
                probe.assert_not_called()

    def test_failed_whole_round_resets_unconfirmed_streak(self):
        prior = {"old":{"name":"unchanged"}, "_delist":{"version":1,"round":1,
                 "records":{"old":{"streak":2,"last_round":1,"confirmed":False}}}}
        for module, discover in [(honey,"fetch_all_products"),(rose,"discover_products")]:
            with patch.object(sys,"argv",[module.__name__]), \
                 patch.object(module,discover,side_effect=ValueError("bad catalog")), \
                 patch.object(module,"load_state",return_value=deepcopy(prior)), \
                 patch.object(module,"save_state") as save, patch.object(module,"probe_delist") as probe:
                module.main()
                probe.assert_not_called()
                final=save.call_args.args[0]
                self.assertEqual(final["_delist"]["records"]["old"]["streak"],0)
                self.assertEqual(final["old"],prior["old"])
        state={chal.JP_STATE_KEY:deepcopy(prior),chal.OFFICIAL_SERIES_STATE:{"codes":["old"]}}
        with patch.object(chal,"japan_catalog",side_effect=ValueError("bad catalog")),patch.object(chal,"save_state") as save:
            self.assertRaises(ValueError,chal.check_japan_stock,state)
            self.assertEqual(state[chal.JP_STATE_KEY]["_delist"]["records"]["old"]["streak"],0)
            self.assertEqual(state[chal.OFFICIAL_SERIES_STATE],{"codes":["old"]})
            save.assert_called_once()

    def test_chalmiere_nested_state_three_rounds_and_restock(self):
        a=chal_item("BL645X04C")
        other=chal_item("LD91X12C")
        state={chal.JP_STATE_KEY:{"products":{"BL645X04C":a,"LD91X12C":other},"pending":{},"baseline_unparsed":[]},
               chal.OFFICIAL_SERIES_STATE:{"codes":["historic"]}}
        with patch.object(chal,"japan_catalog",return_value={"LD91X12C":other["url"]}), \
             patch.object(chal,"load_japan_snapshot",return_value={"LD91X12C":other}), \
             patch.object(chal,"probe_delist",return_value="DELISTED"), \
             patch.object(chal,"send_email",return_value=True) as mail, \
             patch.object(chal,"deliver_japan_pending"),patch.object(chal,"save_state"):
            chal.check_japan_stock(state)
            chal.check_japan_stock(state)
            mail.assert_not_called()
            chal.check_japan_stock(state)
            mail.assert_called_once()
            self.assertIn("BL645X04C",confirmed_keys(state[chal.JP_STATE_KEY]))
            chal.check_japan_stock(state)
            mail.assert_called_once()
        self.assertEqual(state[chal.OFFICIAL_SERIES_STATE],{"codes":["historic"]})
        with patch.object(chal,"japan_catalog",return_value={"BL645X04C":a["url"],"LD91X12C":other["url"]}), \
             patch.object(chal,"load_japan_snapshot",return_value={"BL645X04C":a,"LD91X12C":other}), \
             patch.object(chal,"probe_delist") as probe,patch.object(chal,"deliver_japan_pending"), \
             patch.object(chal,"save_state"):
            chal.check_japan_stock(state)
            probe.assert_not_called()
        events=list(state[chal.JP_STATE_KEY]["pending"].values())
        self.assertEqual([v["type"] for v in events],["RESTOCK"])


class EvidenceTests(unittest.TestCase):
    def test_honey_only_exact_json_404(self):
        rid=HROOT
        url=honey.PRODUCTS_API+"/"+rid+"?with=aux,belonging_to,indexsummary"
        d={"success":False,"status":"Not Found","statuscode":404,"system_status":"normal","cause":rid}
        def err(status, payload):
            return HTTPError(url,status,"error",{},io.BytesIO(payload))
        with patch.object(honey,"urlopen",side_effect=err(404,json.dumps(d).encode())):
            self.assertEqual(honey.exact_product_record(rid)[0],"DELISTED")
        with patch.object(honey,"urlopen",side_effect=err(404,b"<html>404</html>")):
            self.assertEqual(honey.exact_product_record(rid)[0],"UNKNOWN")
        with patch.object(honey,"urlopen",side_effect=err(406,json.dumps(d).encode())):
            self.assertEqual(honey.exact_product_record(rid)[0],"UNKNOWN")
        with patch.object(honey,"exact_product_record",side_effect=[("DELISTED",{}),("LIVE",{"product_number":"NJJ0067C"})]):
            self.assertEqual(honey.probe_delist({"roots":[HROOT,OTHERROOT],"code":"NJJ0067C"}),"LIVE")

    def test_rose_only_exact_invalid_id(self):
        url=rose.SHOP+"/wp-json/wc/store/v1/products/123"
        d={"code":"woocommerce_rest_product_invalid_id","message":"無効な商品 ID。","data":{"status":404}}
        with patch.object(rose,"urlopen",side_effect=HTTPError(url,404,"error",{},io.BytesIO(json.dumps(d).encode()))):
            self.assertEqual(rose.exact_product("123","RM123"),"DELISTED")
        with patch.object(rose,"urlopen",side_effect=HTTPError(url,404,"error",{},io.BytesIO(b"not found"))):
            self.assertEqual(rose.exact_product("123","RM123"),"UNKNOWN")
        with patch.object(rose,"urlopen",side_effect=HTTPError(url,429,"error",{},io.BytesIO(json.dumps(d).encode()))):
            self.assertEqual(rose.exact_product("123","RM123"),"UNKNOWN")

    def test_chalmiere_generic_official_system_error_is_unknown(self):
        a=chal_item("BL645X04C")
        url=a["url"]
        final="https://shop.axesfemme.com/Form/Error.aspx"
        prefix='<div id="ctl00_ContentPlaceHolder1_dvErrorContents" class="dvErrorContents">'
        self.assertEqual(chal.classify_japan_delist("BL645X04C",url,200,final,prefix+"システムエラーが発生しました。システム管理者に連絡してください。</div>"),"UNKNOWN")
        self.assertEqual(chal.classify_japan_delist("BL645X04C",url,404,url,"<html>Not Found</html>"),"UNKNOWN")
        self.assertEqual(chal.classify_japan_delist("BL645X04C",url,200,final,prefix+"指定された商品は存在しません。</div>"),"DELISTED")
        self.assertEqual(chal.classify_japan_delist("BL645X04C",url,200,"https://other.example/Form/Error.aspx",prefix+"指定された商品は存在しません。</div>"),"UNKNOWN")


if __name__ == "__main__":
    unittest.main()
