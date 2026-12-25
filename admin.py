"""Private Telegram administration. No public commands or credential editing."""
import logging
import os
import time
import tomllib
import string
import traceback
from html import escape
from zoneinfo import ZoneInfo
import requests
import psycopg
from psycopg.types.json import Jsonb
from db import initialize, effective_config
from bot import run
from quality import work_key
from pathlib import Path
from PIL import Image
import io

LOG=logging.getLogger("aemeath.admin")
SOURCES=("danbooru","gelbooru","pixiv")
MENU={"inline_keyboard":[[{"text":"Statistics","callback_data":"stats"},{"text":"Queue","callback_data":"queue"}],[{"text":"Settings","callback_data":"settings"},{"text":"Edit caption","callback_data":"caption"}],[{"text":"Pause / resume","callback_data":"pause"}],[{"text":"Publish now","callback_data":"confirm"},{"text":"Health","callback_data":"health"}],[{"text":"Moderation","callback_data":"moderation"}]]}

SESSION=requests.Session()

class TelegramError(RuntimeError):
    def __init__(self,status,description):
        super().__init__("Telegram API failure: "+str(status))
        self.status=status
        self.description=description

def network_detail(exc):
    # Never stringify exceptions: requests may include the bot token in URLs.
    pending=[exc]
    seen=set()
    details=[]
    while pending and len(seen)<20:
        item=pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        code=getattr(item,"errno",None)
        details.append(type(item).__name__+(" errno="+str(code) if isinstance(code,int) else ""))
        for child in (getattr(item,"__cause__",None),getattr(item,"__context__",None),getattr(item,"reason",None),*getattr(item,"args",())):
            if isinstance(child,BaseException):
                pending.append(child)
    return " > ".join(details)

def api(method, **payload):
    # Polling and deletion are safe to retry; sending is not after an ambiguous response.
    attempts=3 if method in ("getUpdates","deleteMessage","answerCallbackQuery") else 1
    for attempt in range(attempts):
        try:
            r=SESSION.post("https://api.telegram.org/bot"+os.environ["BOT_TOKEN"]+"/"+method,json=payload,timeout=(10,45))
            data=r.json()
            if not data.get("ok"):
                raise TelegramError(r.status_code,str(data.get("description","")))
            return data["result"]
        except requests.exceptions.RequestException as exc:
            LOG.warning("Telegram %s network failure: %s",method,network_detail(exc))
            if attempt+1==attempts:
                raise
            time.sleep(2**attempt)


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"],autocommit=True,connect_timeout=10,client_encoding="UTF8")

def save(db,key,value):
    db.execute("INSERT INTO settings VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(key,Jsonb(value)))

def authorized(update, admins):
    m=update.get("message") or update.get("callback_query",{}).get("message") or {}
    actor=(update.get("callback_query") or m).get("from",{})
    return m.get("chat",{}).get("type")=="private" and actor.get("id") in admins and m["chat"]["id"]==actor["id"]

def caption_valid(value):
    fields={"artist","source","url","key","date"}
    try:
        for _,field,spec,conversion in string.Formatter().parse(value):
            if field is not None and (field not in fields or spec or conversion):
                return False
        return bool(value) and len(value.encode("utf-16-le"))//2<=700
    except ValueError:
        return False

def as_text(value):
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value)


MOD={"inline_keyboard":[[{"text":"Recent posts","callback_data":"recent"},{"text":"Blacklist","callback_data":"blacklist"}],[{"text":"Filter log","callback_data":"filterlog"},{"text":"Filter rules","callback_data":"rules"}],[{"text":"Back","callback_data":"menu"}]]}

def moderation(db,cmd,arg,c,chat,cb):
    if cmd=="moderation":
        return "Moderation",MOD
    if cmd=="recent":
        rows=db.execute("SELECT message_id,key FROM art WHERE status='sent' ORDER BY created DESC LIMIT 10").fetchall()
        return "Select a publication",{"inline_keyboard":[[{"text":as_text(k),"callback_data":"post "+str(mid)}] for mid,k in rows if mid is not None]+MOD["inline_keyboard"]}
    if cmd in ("post","reject","rejectdelete"):
        if not arg.isdecimal() or len(arg)>18:
            return "Invalid publication ID",MOD
        rows=db.execute("SELECT a.sha,a.key,m.artist,p.payload,r.deleted,pc.chat_id FROM art a LEFT JOIN art_metadata m USING(sha) LEFT JOIN publication_payload p USING(sha) LEFT JOIN rejected_post r USING(sha) LEFT JOIN publication_chat pc USING(sha) WHERE a.message_id=%s AND a.status='sent'",(int(arg),)).fetchall()
        if len(rows)!=1:
            return "Publication missing or ambiguous",MOD
        sha,key,artist,payload,deleted,target=rows[0]
        sha,key=as_text(sha),as_text(key)
        payload=payload or {}
        wk=work_key(dict(payload,key=key))
        if cmd=="post":
            msg=key+"\n"+as_text(artist)+"\n"+str(payload.get("url",""))+"\n"+str(payload.get("title",""))+"\n"+str(payload.get("description",""))[:500]
            keyboard={"inline_keyboard":[[{"text":"Block work","callback_data":"reject "+arg},{"text":"Block & delete","callback_data":"rejectdelete "+arg}]]+MOD["inline_keyboard"]}
            path=Path(c["archive"])/(sha+".img")
            if path.is_file():
                try:
                    with Image.open(path) as im:
                        im.thumbnail((640,640))
                        buf=io.BytesIO()
                        im.convert("RGB").save(buf,format="JPEG",quality=80)
                    response=requests.post("https://api.telegram.org/bot"+os.environ["BOT_TOKEN"]+"/sendPhoto",data={"chat_id":chat},files={"photo":("preview.jpg",buf.getvalue(),"image/jpeg")},timeout=(10,30))
                    response.raise_for_status()
                except Exception:
                    LOG.warning("Moderation preview unavailable")
            return msg,keyboard
        if not cb:
            return "Select a post using Recent posts first.",MOD
        if not db.execute("SELECT pg_try_advisory_lock(184722,1)").fetchone()[0]:
            return "Publisher busy. Try again.",MOD
        try:
            with db.transaction():
                db.execute("DELETE FROM moderation_override WHERE key=%s",(wk,))
                db.execute("INSERT INTO blocked_work VALUES (%s,'Admin rejected') ON CONFLICT(key) DO UPDATE SET reason=EXCLUDED.reason",(wk,))
                db.execute("INSERT INTO rejected_post(sha) VALUES (%s) ON CONFLICT DO NOTHING",(sha,))
            if cmd=="rejectdelete" and not deleted:
                if target is None:
                    return "Blocked. Legacy post has no recorded channel ID; delete manually.",MOD
                try:
                    api("deleteMessage",chat_id=as_text(target),message_id=int(arg))
                    db.execute("UPDATE rejected_post SET deleted=true WHERE sha=%s",(sha,))
                except TelegramError as exc:
                    if exc.status==400 and "message to delete not found" in exc.description.casefold():
                        db.execute("UPDATE rejected_post SET deleted=true WHERE sha=%s",(sha,))
                        return "Blocked. Telegram message is already absent.",MOD
                    return "Blocked. Telegram deletion rejected (HTTP "+str(exc.status)+").",MOD
                except requests.exceptions.RequestException:
                    return "Blocked. Telegram deletion outcome unknown; retry from Recent posts.",MOD
            return "Work blocked. "+("Telegram deletion confirmed." if cmd=="rejectdelete" else "Telegram post unchanged."),MOD
        finally:
            db.execute("SELECT pg_advisory_unlock(184722,1)")
    if cmd in ("blacklist","filterlog"):
        table="blocked_work" if cmd=="blacklist" else "moderation_event"
        rows=db.execute("SELECT key,reason FROM "+table+" ORDER BY "+("key" if cmd=="blacklist" else "created DESC")+" LIMIT 25").fetchall()
        return ("Blacklist" if cmd=="blacklist" else "Filter log")+"\n\n"+"\n".join(as_text(k)+": "+as_text(v) for k,v in rows)+("\n\n/unblock pixiv:123" if cmd=="blacklist" else ""),MOD
    if cmd=="unblock":
        if not arg or len(arg)>100:
            return "Usage: /unblock pixiv:123",MOD
        with db.transaction():
            row=db.execute("DELETE FROM blocked_work WHERE key=%s RETURNING key",(arg,)).fetchone()
            if row:
                db.execute("INSERT INTO moderation_override VALUES (%s) ON CONFLICT DO NOTHING",(arg,))
        return ("Unblocked; existing image fingerprints retained." if row else "Not found"),MOD
    if cmd=="rules":
        rows=db.execute("SELECT term FROM moderation_rule ORDER BY term LIMIT 50").fetchall()
        return "Custom rules (case-insensitive substring)\n"+"\n".join(as_text(v) for v, in rows)+"\n\n/ruleadd phrase\n/ruledel phrase",MOD
    if cmd in ("ruleadd","ruledel"):
        term=arg.strip()
        if not 2<=len(term)<=100:
            return "Rule must contain 2–100 characters.",MOD
        if cmd=="ruleadd":
            db.execute("INSERT INTO moderation_rule VALUES (%s) ON CONFLICT DO NOTHING",(term,))
        else:
            db.execute("DELETE FROM moderation_rule WHERE term=%s",(term,))
        return "Rule updated. Existing blacklist entries are retained.",MOD
    return "Moderation",MOD

def handle(db,update,base):
    cb=update.get("callback_query")
    m=cb["message"] if cb else update["message"]
    chat=m["chat"]["id"]
    raw=cb["data"] if cb else m.get("text","")
    parts=raw.split(maxsplit=1)
    cmd=parts[0].lstrip("/").split("@",1)[0] if parts else "menu"
    arg=parts[1] if len(parts)>1 else ""
    state_key="caption_edit:"+str(chat)
    editing=db.execute("SELECT value FROM admin_state WHERE key=%s",(state_key,)).fetchone()
    if not cb and editing and editing[0]>time.time() and not raw.startswith("/"):
        cmd,arg="caption",raw
    elif cmd=="cancel":
        db.execute("DELETE FROM admin_state WHERE key=%s",(state_key,))
    c=effective_config(db,base)
    keyboard=MENU
    formatted=False
    if cmd in ("moderation","recent","post","reject","rejectdelete","blacklist","filterlog","unblock","rules","ruleadd","ruledel"):
        msg,keyboard=moderation(db,cmd,arg,c,chat,cb)
    elif cmd=="stats":
        rows=db.execute("SELECT status,count(*) FROM art GROUP BY status ORDER BY status").fetchall()
        sources=db.execute("SELECT split_part(key,':',1),count(*) FROM art WHERE status='sent' GROUP BY 1").fetchall()
        last=db.execute("SELECT to_timestamp(max(created)) FROM art WHERE status='sent'").fetchone()[0]
        counts={as_text(s):n for s,n in rows}
        last_text=last.astimezone(ZoneInfo(c["timezone"])).strftime("%d.%m.%Y %H:%M") if last else "Never"
        msg="<b>📊 Statistics</b>\n\nPublished: <b>"+str(counts.get("sent",0))+"</b>\nUnconfirmed: "+str(counts.get("pending",0))+"\nLast publication: "+escape(last_text)+"\n\n<b>By source</b>\n"+"\n".join(escape(as_text(s).title())+": "+str(n) for s,n in sources)
        periods=db.execute("SELECT count(*) FILTER (WHERE created>%s),count(*) FILTER (WHERE created>%s),count(*) FILTER (WHERE created>%s) FROM art WHERE status='sent'",(time.time()-86400,time.time()-604800,time.time()-2592000)).fetchone()
        duplicates=db.execute("SELECT coalesce(sum(count),0) FROM metrics WHERE name='duplicate'").fetchone()[0]
        msg+="\n\n<b>Last 24h / 7d / 30d</b>\n"+ " / ".join(map(str,periods))+"\nDuplicates rejected: "+str(duplicates)
        formatted=True
    elif cmd=="health":
        rows=db.execute("SELECT source,failures,last_ok,error FROM source_health ORDER BY source").fetchall()
        msg="<b>Source health</b>\n\n"+"\n".join(escape(as_text(s))+": "+("OK" if not n else str(n)+" failures ("+escape(as_text(err))+")") for s,n,_,err in rows)
        formatted=True
    elif cmd=="queue":
        rows=db.execute("SELECT split_part(key,':',1),count(*) FROM queue WHERE key NOT IN (SELECT key FROM seen) AND created >= %s GROUP BY 1",(time.time()-c["max_age_days"]*86400,)).fetchall()
        msg="<b>🖼 Queue</b>\n\nTotal: <b>"+str(sum(n for _,n in rows))+"</b>\n"+"\n".join(escape(as_text(s).title())+": "+str(n)+(" (disabled)" if not c.get(as_text(s),{}).get("enabled") else "") for s,n in rows)
        formatted=True
    elif cmd=="settings":
        hours=", ".join(f"{h:02d}:00" for h in c["hours"])
        sources="\n".join(("🟢 " if c.get(s,{}).get("enabled") else "⚪ ")+s.title() for s in SOURCES)
        msg="<b>⚙ Settings</b>\n\nStatus: "+("Paused" if c.get("paused") else "Active")+"\nSchedule: <b>"+hours+"</b>\nTimezone: "+escape(c["timezone"])+"\n\n<b>Sources</b>\n"+sources+"\n\n<b>Archive</b>\n<code>"+escape(c["archive"])+"</code>\n\n<b>Caption template</b>\n<pre>"+escape(c["caption"])+"</pre>\n<b>Commands</b>\n/hours 9 14 20\n/caption your template\n/source danbooru on\n/reset hours"
        formatted=True
    elif cmd=="pause":
        value=not c.get("paused",False)
        save(db,"paused",value)
        msg="Automatic posting "+("paused" if value else "resumed")
    elif cmd=="hours":
        try:
            hours=sorted(set(map(int,arg.split())))
            if not hours or any(h<0 or h>23 for h in hours):
                raise ValueError()
            save(db,"hours",hours)
            msg="Hours saved: "+str(hours)
        except ValueError:
            msg="Usage: /hours 9 14 20"
    elif cmd=="cancel":
        msg="Editing cancelled."
    elif cmd=="caption" and not arg:
        db.execute("INSERT INTO admin_state VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(state_key,int(time.time())+600))
        msg="Send your new caption as a separate message. Line breaks are preserved. /cancel to abort."
        keyboard={"inline_keyboard":[[{"text":"Cancel","callback_data":"cancel"}]]}
    elif cmd=="caption":
        if caption_valid(arg):
            save(db,"caption",arg)
            db.execute("DELETE FROM admin_state WHERE key=%s",(state_key,))
            actual=effective_config(db,base)["caption"]
            if actual != arg:
                raise RuntimeError("Caption readback mismatch")
            msg="<b>✓ Caption saved</b>\n\n<pre>"+escape(actual)+"</pre>\n<b>Preview</b>\n"+escape(actual.format(artist="Example artist",source="danbooru",url="https://example.org/art",key="example:1",date="2026-01-01"))
            formatted=True
        else:
            msg="Invalid caption. Allowed fields: {artist}, {source}, {url}, {key}, {date}; max 700 UTF-16 units before expansion."
    elif cmd=="source":
        parts=arg.split()
        if len(parts)==2 and parts[0] in SOURCES and parts[1] in ("on","off") and parts[0] in base:
            save(db,parts[0],parts[1]=="on")
            msg="Source updated. Credentials must be configured on the host."
        else:
            msg="Usage: /source danbooru on"
    elif cmd=="reset":
        if arg in ("hours","caption","paused",*SOURCES):
            db.execute("DELETE FROM settings WHERE key=%s",(arg,))
            msg="Restored file default"
        else:
            msg="Usage: /reset hours"
    elif cmd=="confirm":
        msg="Publish one extra image now, outside the schedule?"
        keyboard={"inline_keyboard":[[{"text":"Confirm","callback_data":"publish"},{"text":"Cancel","callback_data":"menu"}]]}
    elif cmd=="publish" and cb:
        if not db.execute("SELECT pg_try_advisory_lock(184722,1)").fetchone()[0]:
            msg="Publisher busy. Try again later."
        else:
            try:
                slot="manual-"+str(cb["id"])
                run(c,db,force_slot=slot)
                row=db.execute("SELECT status FROM art WHERE slot=%s",(slot,)).fetchone()
                msg="Publication: "+(as_text(row[0]) if row else "no eligible image or rejected")
            finally:
                db.execute("SELECT pg_advisory_unlock(184722,1)")
    else:
        msg="Aemeath administration"
    try:
        api("sendMessage",chat_id=chat,text=msg if formatted else msg[:4000],reply_markup=keyboard,**({"parse_mode":"HTML"} if formatted else {}))
    except requests.exceptions.RequestException:
        LOG.warning("Action %s completed; response delivery unknown",cmd)
        # A separate status notification is safe; never replay the action itself.
        try:
            api("sendMessage",chat_id=chat,text="Action completed; original response delivery uncertain.\n"+(msg if not formatted else "Open the menu to refresh.")[:3500],reply_markup=keyboard)
        except Exception:
            LOG.warning("Action status notification unavailable")

def main():
    logging.basicConfig(level=logging.INFO)
    admins={int(x) for x in os.environ.get("ADMIN_IDS","").replace(","," ").split()}
    if not admins or any(x<=0 for x in admins):
        raise SystemExit("Set ADMIN_IDS to trusted numeric Telegram user IDs")
    while True:
        try:
            with connect() as db:
                if not db.execute("SELECT pg_try_advisory_lock(184722,2)").fetchone()[0]:
                    raise RuntimeError("Another admin poller is active")
                initialize(db)
                row=db.execute("SELECT value FROM admin_state WHERE key='offset'").fetchone()
                offset=row[0] if row else 0
                while True:
                    updates=api("getUpdates",offset=offset,timeout=30,allowed_updates=["message","callback_query"])
                    for update in updates:
                        offset=update["update_id"]+1
                        # Consume before side effects: never replay a manual publication after a crash.
                        db.execute("INSERT INTO admin_state VALUES ('offset',%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(offset,))
                        if not authorized(update,admins):
                            continue
                        try:
                            if "callback_query" in update:
                                try:
                                    api("answerCallbackQuery",callback_query_id=update["callback_query"]["id"])
                                except Exception:
                                    LOG.warning("Callback acknowledgement unavailable; continuing action")
                            with open("/etc/aemeath/config.toml","rb") as f:
                                base=tomllib.load(f)
                            handle(db,update,base)
                        except Exception as e:
                            LOG.warning("Admin action failed: %s at %s",type(e).__name__, " > ".join(f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}" for frame in traceback.extract_tb(e.__traceback__)))
                            try:
                                message=update.get("message") or update.get("callback_query",{}).get("message")
                                api("sendMessage",chat_id=message["chat"]["id"],text="Action failed ("+type(e).__name__+"). Check the service journal.",reply_markup=MENU)
                            except Exception:
                                pass
        except Exception as e:
            LOG.warning("Admin connection failed: %s",type(e).__name__)
            time.sleep(10)

if __name__=="__main__":
    main()
