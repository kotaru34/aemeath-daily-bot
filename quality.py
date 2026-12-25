from PIL import Image, ImageOps
import math

def dhash(im):
    px=list(ImageOps.grayscale(im).resize((9,8),Image.Resampling.LANCZOS).tobytes())
    return format(sum((px[y*9+x]>px[y*9+x+1]) << (y*8+x) for y in range(8) for x in range(8)),"016x")

def signatures(im):
    w,h=im.size
    result=[]
    for left,top,right,bottom in ((0,0,0,0),(.08,.08,.08,.08),(.16,.16,.16,.16),(.25,.25,.25,.25),(.25,0,0,0),(0,0,.25,0),(0,.25,0,0),(0,0,0,.25)):
        x0, y0 = int(w*left), int(h*top)
        x1, y1 = max(x0+1,int(w*(1-right))), max(y0+1,int(h*(1-bottom)))
        crop = im.crop((x0, y0, x1, y1))
        result.extend((dhash(crop),dhash(ImageOps.mirror(crop))))
    return result

def similar(a,b,threshold=3):
    # Require two distinct matches in both directions; ignore flat hashes.
    a={int(x,16) for x in a if 8<=int(x,16).bit_count()<=56}
    b={int(x,16) for x in b if 8<=int(x,16).bit_count()<=56}
    return min(sum(any((x^y).bit_count()<=threshold for y in b) for x in a),sum(any((x^y).bit_count()<=threshold for x in a) for y in b))>=2

def rank(p,created,now,recent):
    try:
        score=max(0,min(100000,int(p.get("score",0) or 0)))
    except (ValueError,TypeError):
        score=0
    return -max(0,(now-created)/86400)+0.35*math.log1p(score)-2*recent.get(p.get("artist","Unknown"),0)

def commercial_reason(title="",caption="",tags=()):
    import re
    import unicodedata
    from html import unescape
    def norm(s):
        return unicodedata.normalize("NFKC",unescape(str(s or ""))).casefold()
    title=norm(title)
    caption=norm(caption)
    tags={norm(t).replace(" ","_") for t in tags}
    if tags & {"advertisement","merchandise","product_photo","お品書き","商品宣伝","商品宣传","通販告知"}:
        return "commercial tag"
    if re.search(r"お品書き|頒布物一覧|通販告知|商品宣传|商品宣傳|周边预售|周邊預售|merch(?:andise)?\s+(?:catalog(?:ue)?|pre[- ]?order|announcement)|price list",title):
        return "commercial title"
    if re.search(r"通販予約|通販開始|予約受付|预售|預售|pre[- ]?orders?\s+(?:open|now)",caption) and re.search(r"booth|メロンブックス|通販|商品|merch|shop|store|周边|周邊",caption):
        return "commercial offer"
    return None

def work_key(p):
    import re
    match=re.search(r"^pixiv:(\d+):\d+$",p["key"])
    if not match:
        match=re.search(r"^https://(?:www\.)?pixiv\.net/(?:en/)?artworks/(\d+)(?:[/?#]|$)",p.get("url",""))
    return "pixiv:"+match.group(1) if match else p["key"]

def custom_reason(p,rules):
    import unicodedata
    from html import unescape
    def norm(s):
        return unicodedata.normalize("NFKC",unescape(str(s or ""))).casefold()
    fields=[p.get("title"),p.get("description"),*p.get("tags",[])]
    for rule in rules:
        if rule and any(norm(rule) in norm(field) for field in fields):
            return "Custom rule: "+rule
    return None

def pixiv_reason(p):
    import unicodedata
    if p.get("source")!="pixiv":
        return None
    if type(p.get("page_count")) is not int or p["page_count"]!=1:
        return "Pixiv: multi-page or unverified page count"
    tags={unicodedata.normalize("NFKC",str(t)).casefold().strip() for t in p.get("tags",[])}
    if not tags & {"aemeath","エイメス","爱弥斯","愛彌斯"}:
        return "Pixiv: missing exact Aemeath tag"
    return None
