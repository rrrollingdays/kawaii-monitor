"""Independent one-shot official public-page audit, no stock API, emails or state writes."""
import json, time, gzip, os, logging, base64
from datetime import datetime, timezone
from collections import Counter
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from honeymew_monitor import fetch_all_products, root_identity
from honeymew_rendered import scan_catalog

PUBLIC_KEY = b"""-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAxX7oT4rPH4/l74fi0ij/
TLi7TGG9TQ2SWYMwu9050EWnwGF5yNGC9JIHBkiXKycr4JyNMYbzvZtG1F5AA9Ah
axuKraZh9iNWWQZ0ahH9jc43/fZXM8PVh68MfRzQcRPcIXk6vlom/nnwpYqoDQDq
Pf8SIPuB0/4eYLtzK1MCbGwmjiETQ+5FHevgpOjI0kwtVchhLS3kltRObathMAs8
lvAZpUPQrIK7czP+qyvq+qVXevHax0LX8x0EwMvvjB7TqFqJyEYiLuxoNgCYh+u7
3UX7xJRNFZsjQBsoE87bLw1YNlOQw9V/Ot/M19+l7l5BgHSFRPyRPhK5VPZvFpvN
tnSZAN7lH9ZwJXfkrIrIeMNyIzmMtT9BbzWUksgG3o8Y4+OvEsBYv2subxFiHUh1
feWYdQH8OnakdpsGpCn32KrjSw1YB5/Y8rqGSzNVyS6tofXVLaa0sh1LrAjWPaIi
kQg3baNiTrmkWBLiafALwYpeF+LZr62ox6ww8I1++d0NAgMBAAE=
-----END PUBLIC KEY-----"""
def b64(x):
    return base64.b64encode(x).decode("ascii")
def main():
    logging.disable(logging.CRITICAL)
    start=time.monotonic()
    began=datetime.now(timezone.utc).isoformat()
    records=fetch_all_products()
    specs={}
    codes={}
    for p in records:
        ident=root_identity(p)
        assert ident, "catalog identity missing"
        root, code = ident["root_id"], ident["style_code"]
        assert codes.setdefault(code,root)==root, "duplicate root code"
        spec=specs.setdefault(root,{"code":code,"colors":{}})
        color=p.get("color_japanese")
        assert spec["code"]==code and isinstance(color,str) and color.strip(), "ambiguous identity"
        assert color not in spec["colors"], "duplicate color"
        sizes=[]
        for s in json.loads(p["sku"]):
            tags=s.get("tags")
            assert tags and isinstance(tags,list), "missing size"
            size=tags[0].get("label") or tags[0].get("name")
            assert isinstance(size,str) and size.strip() and size not in sizes, "missing/duplicate size"
            sizes.append(size)
        assert sizes, "empty size"
        spec["colors"][color]=sizes
    print("CATALOG",len(specs),"ROOTS",len(records),"COLORS",sum(len(s) for p in specs.values() for s in p["colors"].values()),"SKUS",flush=True)
    out=scan_catalog(specs,workers=4,budget=1020)
    assert set(out)==set(specs)
    result={"started_at":began,"finished_at":datetime.now(timezone.utc).isoformat(),"products":out}
    key=AESGCM.generate_key(bit_length=256); nonce=os.urandom(12)
    ciphertext=AESGCM(key).encrypt(nonce,gzip.compress(json.dumps(result,ensure_ascii=False,separators=(",",":")).encode()),b"honeymew-rendered-audit-v1")
    wrapped=load_pem_public_key(PUBLIC_KEY).encrypt(key,padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    with open("honeymew_rendered_encrypted.json","w") as f:
        json.dump({"format":"honeymew-rendered-audit-v1","key":b64(wrapped),"nonce":b64(nonce),"ciphertext":b64(ciphertext)},f)
    print("PAGES",dict(Counter(x["page_state"] for x in out.values())))
    print("SKUS",dict(Counter(s for x in out.values() for s in x["rows"].values())))
    print("ELAPSED",round(time.monotonic()-start,2),flush=True)
if __name__=="__main__":
    main()
