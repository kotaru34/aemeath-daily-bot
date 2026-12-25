import argparse
import datetime as dt
import hashlib
import io
import logging
import os
import re
import psycopg
from psycopg.types.json import Jsonb
import warnings
from db import initialize, effective_config
from quality import signatures, similar, rank, dhash, commercial_reason, work_key, custom_reason, pixiv_reason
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

def attribution(p):
    artist=p.get("tag_string_artist") or "Unknown"
    artist=artist.replace("_"," ")
    source=str(p.get("source") or "")
    u=urlparse(source)
    if u.scheme=="https" and u.hostname and (u.hostname=="pximg.net" or u.hostname.endswith(".pximg.net")):
        match=re.search(r"/(\d+)_p\d+(?:_[^/]*)?\.[a-zA-Z0-9]+$",u.path)
        if match:
            return artist,"pixiv","https://www.pixiv.net/artworks/"+match.group(1)
    if u.scheme=="https" and u.hostname in ("www.pixiv.net","pixiv.net") and re.search(r"/artworks/\d+",u.path):
        return artist,"pixiv",source
    return artist,"danbooru",source if u.scheme=="https" and u.hostname else "https://danbooru.donmai.us/posts/"+str(p["id"])

def candidates(c,db):
    for name in ("danbooru", "gelbooru", "pixiv"):
        s = c.get(name, {})
        if not s.get("enabled"):
            continue
        health=db.execute("SELECT failures,retry_at FROM source_health WHERE source=%s",(name,)).fetchone()
        if health and health[1]>time.time():
            continue
        try:
            if name == "danbooru":
                auth = (os.environ["DANBOORU_LOGIN"], os.environ["DANBOORU_API_KEY"]) if os.getenv("DANBOORU_LOGIN") and os.getenv("DANBOORU_API_KEY") else None
                rows = get("https://danbooru.donmai.us/posts.json", params={"tags": s["tag"]+" rating:g", "limit": 100}, auth=auth).json()
                for p in rows:
                    if p.get("rating") != "g" or p.get("is_deleted") or p.get("is_banned") or not p.get("file_url"):
                        continue
                    artist,credit,url=attribution(p)
                    tags=p.get("tag_string_general","").split()+p.get("tag_string_meta","").split()
                    yield dict(key="danbooru:"+str(p["id"]), image=p["file_url"], url=url, artist=artist, source=name, credit_source=credit, tags=tags, date=p["created_at"], score=p.get("score",0))
            elif name == "gelbooru":
                params = {"page":"dapi","s":"post","q":"index","json":1,"limit":100,"tags":s["tag"]+" rating:general"}
                if not (os.getenv("GELBOORU_API_KEY") and os.getenv("GELBOORU_USER_ID")):
                    raise RuntimeError("Gelbooru credentials missing")
                if os.getenv("GELBOORU_API_KEY"):
                    params.update(api_key=os.environ["GELBOORU_API_KEY"],user_id=os.environ["GELBOORU_USER_ID"])
                rows = get("https://gelbooru.com/index.php",params=params).json()
                if not isinstance(rows,(dict,list)) or (isinstance(rows,dict) and ("error" in rows or "success" in rows and not rows["success"])):
                    raise RuntimeError("Gelbooru API error")
                for p in rows.get("post",[]) if isinstance(rows,dict) else rows:
                    if p.get("rating") not in ("general","g") or not p.get("file_url"):
                        continue
                    yield dict(key="gelbooru:"+str(p["id"]),image=p["file_url"],url="https://gelbooru.com/index.php?page=post&s=view&id="+str(p["id"]),artist="See source",source=name,tags=p.get("tags","").split(),date=p["created_at"],score=p.get("score",0))
            else:
                from pixivpy3 import AppPixivAPI
                api = AppPixivAPI(timeout=30)
                api.auth(refresh_token=os.environ["PIXIV_REFRESH_TOKEN"])
                result = api.search_illust(s["tag"],search_target="exact_match_for_tags",sort="date_desc")
                if result.get("error"):
                    raise RuntimeError("Pixiv API error")
                for p in result.get("illusts",[]):
                    if p.get("x_restrict") != 0 or p.get("sanity_level",99)>4 or p.get("type")!="illust":
                        continue
                    tags=[v for tag in p.get("tags",[]) for v in (tag.get("name"),tag.get("translated_name")) if v]
                    pages = p.get("meta_pages") or [{"image_urls":p.get("meta_single_page",{})}]
                    for i,page in enumerate(pages):
                        u=page["image_urls"].get("original") or page["image_urls"].get("original_image_url")
                        if u:
                            yield dict(key=f"pixiv:{p.id}:{i}",image=u,url=f"https://www.pixiv.net/artworks/{p.id}",artist=p.user.name,source=name,page_count=p.get("page_count"),title=p.get("title",""),description=p.get("caption",""),tags=tags,date=p.create_date,score=p.get("total_bookmarks",0))
            db.execute("INSERT INTO source_health(source,last_ok) VALUES (%s,%s) ON CONFLICT(source) DO UPDATE SET failures=0,last_ok=EXCLUDED.last_ok,retry_at=0,error=NULL",(name,time.time()))
        except Exception as e:
            failures=(health[0] if health else 0)+1
            db.execute("INSERT INTO source_health(source,failures,retry_at,error) VALUES (%s,%s,%s,%s) ON CONFLICT(source) DO UPDATE SET failures=EXCLUDED.failures,retry_at=EXCLUDED.retry_at,error=EXCLUDED.error",(name,failures,time.time()+min(21600,900*2**min(failures-1,5)),type(e).__name__))
            LOG.warning("Source %s failed: %s",name,type(e).__name__)

def date_of(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()
    except ValueError:
        return dt.datetime.strptime(s,"%a %b %d %H:%M:%S %z %Y").timestamp()

def fingerprint(im):
    return dhash(im)

def duplicate(db, sha, dh, distance):
    return any(s==sha or (int(h,16)^int(dh,16)).bit_count()<=distance for s,h in db.execute("SELECT sha,dh FROM art"))

def download(p,c):
    headers={"Referer":"https://www.pixiv.net/"} if p["source"]=="pixiv" else {}
    u=urlparse(p["image"])
    allowed={"danbooru":("donmai.us",),"gelbooru":("gelbooru.com","gelbooru.net"),"pixiv":("pximg.net",)}[p["source"]]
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

def metric(db,name):
    db.execute("INSERT INTO metrics VALUES (CURRENT_DATE,%s,1) ON CONFLICT(day,name) DO UPDATE SET count=metrics.count+1",(name,))

def eligible(db,p):
    key=work_key(p)
    reason=pixiv_reason(p)
    if reason:
        db.execute("INSERT INTO moderation_event(key,reason) VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET reason=EXCLUDED.reason",(key,reason))
        return False
    if db.execute("SELECT 1 FROM blocked_work WHERE key=%s",(key,)).fetchone():
        return False
    if db.execute("SELECT 1 FROM moderation_override WHERE key=%s",(key,)).fetchone():
        return "tags" in p
    rules=[v.decode("utf-8") if isinstance(v,bytes) else v for v, in db.execute("SELECT term FROM moderation_rule ORDER BY term")]
    reason=commercial_reason(p.get("title"),p.get("description"),p.get("tags",[])) or custom_reason(p,rules)
    if reason:
        db.execute("INSERT INTO blocked_work VALUES (%s,%s) ON CONFLICT DO NOTHING",(key,reason))
        db.execute("INSERT INTO moderation_event(key,reason) VALUES (%s,%s) ON CONFLICT DO NOTHING",(key,reason))
        return False
    return "tags" in p

def publish(db,c,p,slot):
    if not eligible(db,p):
        return False
    data,im=download(p,c)
    sha=hashlib.sha256(data).hexdigest()
    dh=fingerprint(im)
    hashes=signatures(im)
    if duplicate(db,sha,dh,c["hash_distance"]) or any(similar(hashes,h) for h, in db.execute("SELECT hashes FROM fingerprints")):
        db.execute("INSERT INTO seen VALUES (%s) ON CONFLICT DO NOTHING",(p["key"],))
        metric(db,"duplicate")
        return False
    caption=c["caption"].format(**dict(p,source=p.get("credit_source",p["source"])))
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
        db.execute("INSERT INTO fingerprints VALUES (%s,%s)",(sha,hashes))
        db.execute("INSERT INTO publication_chat VALUES (%s,%s)",(sha,str(c["chat_id"])))
        db.execute("INSERT INTO publication_payload VALUES (%s,%s)",(sha,Jsonb(p)))
        db.execute("INSERT INTO art_metadata VALUES (%s,%s)",(sha,p.get("artist","Unknown")))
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
            if response.status_code==429:
                delay=max(60,min(86400,int(result.get("parameters",{}).get("retry_after",60))))
                db.execute("INSERT INTO admin_state VALUES ('telegram_retry',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(int(time.time())+delay,))
            metric(db,"telegram_rejected")
            LOG.warning("Telegram rejected post: HTTP %s",response.status_code)
        else:
            LOG.warning("Telegram outcome unknown; reserved to prevent duplicates")
    except Exception as e:
        LOG.warning("Telegram outcome unknown: %s",type(e).__name__)
    return True

def notify_sources(db,c):
    for source,failures in db.execute("SELECT source,failures FROM source_health"):
        if not c.get(source,{}).get("enabled"):
            continue
        for raw in os.getenv("ADMIN_IDS","").replace(","," ").split():
            if not raw.isdecimal():
                continue
            key="source_alert:"+source+":"+raw
            row=db.execute("SELECT value FROM admin_state WHERE key=%s",(key,)).fetchone()
            last=row[0] if row else 0
            now=int(time.time())
            if failures>=3 and (not last or now-last>=86400):
                message=f"Source {source}: {failures} consecutive failures. See Health."
                value=now
            elif failures==0 and last:
                message=f"Source {source}: recovered."
                value=0
            else:
                continue
            try:
                response=HTTP.post("https://api.telegram.org/bot"+os.environ["BOT_TOKEN"]+"/sendMessage",json={"chat_id":int(raw),"text":message},timeout=(5,10))
                if response.json().get("ok"):
                    db.execute("INSERT INTO admin_state VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(key,value))
            except Exception as e:
                LOG.warning("Source alert failed: %s",type(e).__name__)

def run(c,db,force_slot=None):
    now=dt.datetime.now(ZoneInfo(c["timezone"]))
    cutoff=time.time()-c["max_age_days"]*86400
    db.execute("DELETE FROM queue WHERE created<%s OR key IN (SELECT key FROM seen)",(cutoff,))
    for p in candidates(c,db):
        try:
            if not eligible(db,p):
                continue
            created=date_of(p["date"])
            if cutoff<=created<=time.time():
                db.execute("INSERT INTO queue(key,created,payload) SELECT %s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key=%s) ON CONFLICT (key) DO UPDATE SET payload=EXCLUDED.payload",(p["key"],created,Jsonb(p),p["key"]))
        except (ValueError,TypeError,KeyError):
            continue
    for key,payload in db.execute("SELECT key,payload FROM queue").fetchall():
        if not eligible(db,payload):
            db.execute("DELETE FROM queue WHERE key=%s",(key,))
    notify_sources(db,c)
    LOG.info("Queue: %s candidates", db.execute("SELECT count(*) FROM queue WHERE key NOT IN (SELECT key FROM seen)").fetchone()[0])
    now=dt.datetime.now(ZoneInfo(c["timezone"]))
    if not force_slot and (c.get("paused") or now.hour not in c["hours"]):
        return
    slot=force_slot or now.strftime("%Y-%m-%d-%H")
    if db.execute("SELECT 1 FROM art WHERE slot=%s",(slot,)).fetchone():
        return
    cooldown=db.execute("SELECT value FROM admin_state WHERE key='telegram_retry'").fetchone()
    if cooldown and cooldown[0]>time.time():
        return
    recent=dict(db.execute("SELECT artist,count(*) FROM art_metadata JOIN art USING(sha) WHERE status='sent' AND created>%s GROUP BY artist",(time.time()-7*86400,)).fetchall())
    rows=db.execute("SELECT payload,created FROM queue WHERE key NOT IN (SELECT key FROM seen) AND split_part(key, ':', 1)=ANY(%s) AND NOT EXISTS (SELECT 1 FROM retry_queue r WHERE r.key=queue.key AND r.retry_at>%s) ORDER BY created DESC LIMIT 100",([s for s in ("danbooru","gelbooru","pixiv") if c.get(s,{}).get("enabled")],time.time())).fetchall()
    for p,created in sorted(rows,key=lambda row:rank(row[0],row[1],time.time(),recent),reverse=True)[:20]:

        try:
            if publish(db,c,p,slot):
                break
        except Exception as e:
            db.execute("INSERT INTO retry_queue VALUES (%s,1,%s) ON CONFLICT(key) DO UPDATE SET failures=retry_queue.failures+1,retry_at=%s",(p["key"],time.time()+3600,time.time()+3600))
            metric(db,"candidate_failed")
            LOG.warning("Candidate %s failed: %s",p["key"],type(e).__name__)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",default="/etc/aemeath/config.toml")
    parser.add_argument("--source",choices=["danbooru","gelbooru","pixiv"])
    parser.add_argument("command",choices=["run","stats","check-source"],default="run",nargs="?")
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
        if args.command=="check-source":
            if not args.source:
                parser.error("check-source requires --source")
            for name in ("danbooru","gelbooru","pixiv"):
                c.setdefault(name,{})["enabled"]=name==args.source
            db.execute("UPDATE source_health SET retry_at=0 WHERE source=%s",(args.source,))
            items=[p for p in candidates(c,db) if eligible(db,p)]
            health=db.execute("SELECT failures,error FROM source_health WHERE source=%s",(args.source,)).fetchone()
            print("Source:",args.source,"Candidates:",len(items),"Health:",health)
            if not health or health[0] or not items:
                raise SystemExit(1)
            for item in items[:5]:
                try:
                    data,im=download(item,c)
                    print("Image OK:",im.size,len(data))
                    return
                except Exception as e:
                    LOG.warning("Probe image failed: %s",type(e).__name__)
            raise SystemExit(1)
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
