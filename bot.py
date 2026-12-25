import argparse
import datetime as dt
import hashlib
import io
import logging
import os
import psycopg
from psycopg.types.json import Jsonb
import warnings
from db import initialize, effective_config
import time
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlparse
import requests
from PIL import Image, ImageOps

LOG = logging.getLogger("aemeath")
Image.MAX_IMAGE_PIXELS = 16_000_000
warnings.simplefilter('error', Image.DecompressionBombWarning)
HTTP = requests.Session()
HTTP.headers["User-Agent"] = "AemeathDailyBot/1.0 (scheduled fan art aggregator)"

def get(url, **kwargs):
    r = HTTP.get(url, timeout=(10, 30), **kwargs)
    r.raise_for_status()
    return r

def candidates(c):
    for name in ("danbooru", "gelbooru", "pixiv"):
        s = c.get(name, {})
        if not s.get("enabled"):
            continue
        try:
            if name == "danbooru":
                auth = (os.environ["DANBOORU_LOGIN"], os.environ["DANBOORU_API_KEY"]) if os.getenv("DANBOORU_LOGIN") and os.getenv("DANBOORU_API_KEY") else None
                rows = get("https://danbooru.donmai.us/posts.json", params={"tags": s["tag"]+" rating:g", "limit": 100}, auth=auth).json()
                for p in rows:
                    if p.get("rating") != "g" or p.get("is_deleted") or p.get("is_banned") or not p.get("file_url"):
                        continue
                    yield dict(key="danbooru:"+str(p["id"]), image=p["file_url"], url=p.get("source") if str(p.get("source","")).startswith("https://") else "https://danbooru.donmai.us/posts/"+str(p["id"]), artist=p.get("tag_string_artist") or "Unknown", source=name, date=p["created_at"])
            elif name == "gelbooru":
                params = {"page":"dapi","s":"post","q":"index","json":1,"limit":100,"tags":s["tag"]+" rating:general"}
                if os.getenv("GELBOORU_API_KEY"):
                    params.update(api_key=os.environ["GELBOORU_API_KEY"],user_id=os.environ["GELBOORU_USER_ID"])
                rows = get("https://gelbooru.com/index.php",params=params).json()
                for p in rows.get("post",[]) if isinstance(rows,dict) else rows:
                    if p.get("rating") not in ("general","g") or not p.get("file_url"):
                        continue
                    yield dict(key="gelbooru:"+str(p["id"]),image=p["file_url"],url="https://gelbooru.com/index.php?page=post&s=view&id="+str(p["id"]),artist="See source",source=name,date=p["created_at"])
            else:
                from pixivpy3 import AppPixivAPI
                api = AppPixivAPI()
                api.auth(refresh_token=os.environ["PIXIV_REFRESH_TOKEN"])
                result = api.search_illust(s["tag"],search_target="exact_match_for_tags",sort="date_desc")
                for p in result.get("illusts",[]):
                    if p.get("x_restrict") != 0 or p.get("sanity_level",99)>4 or p.get("type")!="illust":
                        continue
                    pages = p.get("meta_pages") or [{"image_urls":p.get("meta_single_page",{})}]
                    for i,page in enumerate(pages):
                        u=page["image_urls"].get("original") or page["image_urls"].get("original_image_url")
                        if u:
                            yield dict(key=f"pixiv:{p.id}:{i}",image=u,url=f"https://www.pixiv.net/artworks/{p.id}",artist=p.user.name,source=name,date=p.create_date)
        except Exception as e:
            LOG.warning("Source %s failed: %s",name,type(e).__name__)

def date_of(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()
    except ValueError:
        return dt.datetime.strptime(s,"%a %b %d %H:%M:%S %z %Y").timestamp()

def fingerprint(im):
    im = ImageOps.grayscale(im).resize((9,8),Image.Resampling.LANCZOS)
    px=list(im.getdata())
    return format(sum((px[y*9+x]>px[y*9+x+1]) << (y*8+x) for y in range(8) for x in range(8)),"016x")

def duplicate(db, sha, dh, distance):
    return any(s==sha or (int(h,16)^int(dh,16)).bit_count()<=distance for s,h in db.execute("SELECT sha,dh FROM art"))

def download(p,c):
    headers={"Referer":"https://www.pixiv.net/"} if p["source"]=="pixiv" else {}
    u=urlparse(p["image"])
    allowed={"danbooru":("donmai.us",),"gelbooru":("gelbooru.com",),"pixiv":("pximg.net",)}[p["source"]]
    if u.scheme!="https" or u.username or u.password or u.port not in (None,443) or not any(u.hostname==h or (u.hostname or "").endswith("."+h) for h in allowed):
        raise ValueError("HTTPS required")
    with get(p["image"],stream=True,headers=headers,allow_redirects=False) as r:
        if r.status_code != 200:
            raise ValueError("unexpected image response")
        data=bytearray()
        for chunk in r.iter_content(65536):
            data.extend(chunk)
            if len(data)>c["max_download_mb"]*1024*1024:
                raise ValueError("image too large")
    im=Image.open(io.BytesIO(data))
    if im.format not in ("JPEG","PNG","WEBP") or getattr(im,"is_animated",False):
        raise ValueError("unsupported image")
    im=ImageOps.exif_transpose(im).convert("RGB")
    return bytes(data),im

def publish(db,c,p,slot):
    data,im=download(p,c)
    sha=hashlib.sha256(data).hexdigest()
    dh=fingerprint(im)
    if duplicate(db,sha,dh,c["hash_distance"]):
        db.execute("INSERT INTO seen VALUES (%s) ON CONFLICT DO NOTHING",(p["key"],))
        return False
    caption=c["caption"].format(**p)
    if len(caption.encode("utf-16-le"))//2>1024:
        raise ValueError("caption too long")
    im.thumbnail((2400,2400))
    if max(im.size)/min(im.size)>20:
        raise ValueError("unsupported aspect ratio")
    buf=io.BytesIO()
    im.save(buf,format="JPEG",quality=92)
    archive=Path(c["archive"])/(sha+".img")
    tmp=archive.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(archive)
    # Reserve before network I/O: ambiguous outcomes are never retried automatically.
    with db.transaction():
        db.execute("INSERT INTO art VALUES (%s,%s,%s,%s,%s,%s,%s)",(sha,dh,p["key"],slot,"pending",time.time(),None))
        db.execute("INSERT INTO seen VALUES (%s) ON CONFLICT DO NOTHING",(p["key"],))
    try:
        response=HTTP.post("https://api.telegram.org/bot"+os.environ["BOT_TOKEN"]+"/sendPhoto",data={"chat_id":c["chat_id"],"caption":caption},files={"photo":("art.jpg",buf.getvalue(),"image/jpeg")},timeout=(10,60))
        result=response.json()
        if result.get("ok"):
            with db.transaction():
                db.execute("UPDATE art SET status='sent',message_id=%s WHERE sha=%s",(result["result"]["message_id"],sha))
        elif result.get("ok") is False and response.status_code in (400,401,403,429):
            with db.transaction():
                db.execute("DELETE FROM art WHERE sha=%s",(sha,))
                db.execute("DELETE FROM seen WHERE key=%s",(p["key"],))
            archive.unlink(missing_ok=True)
            LOG.warning("Telegram rejected post: HTTP %s",response.status_code)
        else:
            LOG.warning("Telegram outcome unknown; reserved to prevent duplicates")
    except Exception as e:
        LOG.warning("Telegram outcome unknown: %s",type(e).__name__)
    return True

def run(c,db,force_slot=None):
    now=dt.datetime.now(ZoneInfo(c["timezone"]))
    cutoff=time.time()-c["max_age_days"]*86400
    db.execute("DELETE FROM queue WHERE created<%s OR key IN (SELECT key FROM seen)",(cutoff,))
    for p in candidates(c):
        try:
            created=date_of(p["date"])
            if cutoff<=created<=time.time():
                db.execute("INSERT INTO queue(key,created,payload) SELECT %s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key=%s) ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload",(p["key"],created,Jsonb(p),p["key"]))
        except (ValueError,TypeError,KeyError):
            continue
    LOG.info("Queue: %s candidates", db.execute("SELECT count(*) FROM queue WHERE key NOT IN (SELECT key FROM seen)").fetchone()[0])
    now=dt.datetime.now(ZoneInfo(c["timezone"]))
    if not force_slot and (c.get("paused") or now.hour not in c["hours"]):
        return
    slot=force_slot or now.strftime("%Y-%m-%d-%H")
    if db.execute("SELECT 1 FROM art WHERE slot=%s",(slot,)).fetchone():
        return
    for p, in db.execute("SELECT payload FROM queue WHERE key NOT IN (SELECT key FROM seen) AND split_part(key, ':', 1)=ANY(%s) ORDER BY created DESC LIMIT 20",([s for s in ("danbooru","gelbooru","pixiv") if c.get(s,{}).get("enabled")],)):

        try:
            if publish(db,c,p,slot):
                break
        except Exception as e:
            LOG.warning("Candidate %s failed: %s",p["key"],type(e).__name__)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",default="/etc/aemeath/config.toml")
    parser.add_argument("command",choices=["run","stats"],default="run",nargs="?")
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with open(args.config,"rb") as f:
        c=tomllib.load(f)
    Path(c["archive"]).mkdir(parents=True,exist_ok=True)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10, client_encoding="UTF8") as db:
        if not db.execute("SELECT pg_try_advisory_lock(184722, 1)").fetchone()[0]:
            LOG.info("Another worker is active")
            return
        initialize(db)
        c=effective_config(db,c)
        if args.command=="stats":
            print("Posts:",db.execute("SELECT status,count(*) FROM art GROUP BY status").fetchall())
            print("Seen:",db.execute("SELECT count(*) FROM seen").fetchone()[0])
            print("Queue:",db.execute("SELECT count(*) FROM queue").fetchone()[0])
            return
        if not os.getenv("BOT_TOKEN"):
            raise SystemExit("BOT_TOKEN missing")
        run(c,db)
        for sha, in db.execute("SELECT sha FROM art WHERE created<%s AND status='sent'",(time.time()-c["keep_days"]*86400,)):
            (Path(c["archive"])/(sha+".img")).unlink(missing_ok=True)

if __name__=="__main__":
    main()
