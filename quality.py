from PIL import Image, ImageOps
import math

def dhash(im):
    px=list(ImageOps.grayscale(im).resize((9,8),Image.Resampling.LANCZOS).getdata())
    return format(sum((px[y*9+x]>px[y*9+x+1]) << (y*8+x) for y in range(8) for x in range(8)),"016x")

def signatures(im):
    w,h=im.size
    result=[]
    for fraction in (0,0.08,0.16):
        x,y=int(w*fraction),int(h*fraction)
        crop=im.crop((x,y,w-x,h-y))
        result.extend((dhash(crop),dhash(ImageOps.mirror(crop))))
    return result

def similar(a,b,threshold=3):
    return sum(any((int(x,16)^int(y,16)).bit_count()<=threshold for y in b) for x in set(a))>=2

def rank(p,created,now,recent):
    try:
        score=max(0,min(100000,int(p.get("score",0) or 0)))
    except (ValueError,TypeError):
        score=0
    return -max(0,(now-created)/86400)+0.35*math.log1p(score)-2*recent.get(p.get("artist","Unknown"),0)
