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
