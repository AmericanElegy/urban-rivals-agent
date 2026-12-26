"""Authenticated loopback-only OCR bridge for the opt-in Chrome extension."""
import base64
import binascii
import io
import json
import secrets
from collections import deque
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse
from .vision import VisionSession, RecognitionError
from .mode_policy import VALID_MODES
from .calibration import load_calibration, load_saved_calibration, save_calibration
from .players import PlayerBook
from .recorder import MatchRecorder

SCHEMA="urban-rivals/frame/v1"
MAX_BODY=8*1024*1024


def crop_viewport(image,geometry):
    if geometry is None:
        return image
    if not isinstance(geometry,dict):
        raise ValueError("Invalid viewport geometry")
    names=("x","y","width","height","viewportWidth","viewportHeight")
    import math
    if any(type(geometry.get(n)) not in (int,float) or not math.isfinite(geometry[n]) for n in names):
        raise ValueError("Incomplete viewport geometry")
    x,y,w,h,vw,vh=(geometry[n] for n in names)
    if vw<640 or vh<320 or x<0 or y<0 or w<640 or h<320 or x+w>vw+1 or y+h>vh+1:
        raise ValueError("Canvas is not fully visible")
    sx,sy=image.width/vw,image.height/vh
    if not .5<=sx<=4 or abs(sx-sy)>.02:
        raise ValueError("Screenshot/viewport scale disagreement")
    return image.crop((round(x*sx),round(y*sy),round((x+w)*sx),round((y+h)*sy)))


def validate_frame(data, now=None):
    if data.get("schema")!=SCHEMA:
        raise ValueError("Unknown frame schema")
    url=urlparse(data.get("url",""))
    if (url.scheme,url.netloc,url.path)!=("https","www.urban-rivals.com","/game/play/webgl/"):
        raise ValueError("Only the Urban Rivals browser game is allowed")
    if "focus_resumed" in data and type(data["focus_resumed"]) is not bool:
        raise ValueError("Invalid focus-resume flag")
    timestamp=data.get("captured_at")
    if type(timestamp) not in (int,float) or not 0 <= (now or time.time())-timestamp <= 10:
        raise ValueError("Frame timestamp is stale or in the future")
    if type(data.get("sequence")) is not int or data["sequence"]<1:
        raise ValueError("Invalid frame sequence")
    if not isinstance(data.get("run_id"),str) or not 16<=len(data["run_id"])<=80:
        raise ValueError("Missing run identity")
    if data.get("mode") not in VALID_MODES:
        raise ValueError(f"Unsupported mode: expected one of {VALID_MODES}")
    if type(data.get("execute")) is not bool:
        raise ValueError("Missing explicit inspect/execute mode")
    if "advisor" in data and type(data["advisor"]) is not bool:
        raise ValueError("Invalid advisor flag")


def save_failure_frames(output,run_id,error,frames=None):
    """Keep the last few canvases of a stopped run so failures can be inspected.

    latest-canvas.png is overwritten every frame; this preserves the frames that
    led up to the stop in local/failures/<time>-<run>/ with the error text.
    """
    frames=list(frames if frames is not None else RECENT_FRAMES)
    if not frames:
        return None
    try:
        folder=Path(output)/"failures"/f"{time.strftime('%Y%m%d-%H%M%S')}-{str(run_id or 'run')[:8]}"
        folder.mkdir(parents=True,exist_ok=True)
        for sequence,image in frames:
            image.save(folder/f"frame-{sequence:04d}.png")
        (folder/"error.txt").write_text(str(error),encoding="utf-8")
        return folder
    except OSError:
        return None


RECENT_FRAMES=deque(maxlen=6)
# For the Advisor's Flag button: the last ~15 canvases (about 15-30 s of play)
# and what the session made of each.
FLAG_FRAMES=deque(maxlen=15)
FLAG_RESULTS=deque(maxlen=15)


def save_flag(output,note="",frames=None,results=None):
    """The player pressed Flag: keep what the Advisor saw and read just before,
    in local/flags/<time>/, for checking after the match."""
    frames=list(frames if frames is not None else FLAG_FRAMES)
    results=list(results if results is not None else FLAG_RESULTS)
    folder=Path(output)/"flags"/time.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True,exist_ok=True)
    for sequence,image in frames:
        image.save(folder/f"frame-{sequence:04d}.png")
    with (folder/"readings.jsonl").open("w",encoding="utf-8") as stream:
        for result in results:
            stream.write(json.dumps(result)+"\n")
    note=str(note or "")[:500]
    (folder/"note.txt").write_text(note,encoding="utf-8")
    return folder


# Longer without a picture: the session checks that it is still the same match.
PAUSE_SECONDS=60
ADVISOR_FRAME_LIMIT=4000


def keep_advisor_frame(output,capture,result,sequence,run_id,limit=ADVISOR_FRAME_LIMIT):
    """Keep every Advisor frame (full size, as the reader saw it) with its
    reading in local/advisor-frames/, so a missed suggestion can be replayed
    after the match without the player pressing Flag. The oldest frames are
    deleted past the limit (about 45 matches, 1.5 GB: 22 matches on 23 Dec 2026
    outran the old 1,500 and took the frames of a lost one with them)."""
    folder=Path(output)/"advisor-frames"
    folder.mkdir(parents=True,exist_ok=True)
    stamp=time.strftime("%Y%m%d-%H%M%S")
    name=f"{stamp}-{sequence:05d}.jpg"
    capture.save(folder/name,quality=95)
    with (folder/"readings.jsonl").open("a",encoding="utf-8") as stream:
        stream.write(json.dumps({"frame":name,"run_id":run_id,"time":time.time(),**result})+"\n")
    frames=sorted(folder.glob("*.jpg"))
    for old in frames[:max(0,len(frames)-limit)]:
        old.unlink(missing_ok=True)
    return folder/name


PILL_CORNER=(.01,.11,.085,.24)      # of the canvas; worker.js cuts out the same


def corner_colours(image):
    """Shares of the pill's yellow and purple in the top left corner. The
    spinning pill gives about .11 and .14, the trophy badge alone .03 and 0."""
    import numpy as np
    r,g,b=np.asarray(image.convert("RGB").resize((64,64)),np.int16).transpose(2,0,1)
    return round(float(((r>190)&(g>150)&(b<90)).mean()),3),round(float(((b>130)&(g<70)&(r>90)).mean()),3)


def keep_corners(output,capture,data,run_id):
    """Log the corner where the game shows a spinning pill while the opponent
    has a bet panel open (local/advisor-frames/corners.jsonl). In 20 videos a
    panel closed within a second meant a 0 bet in 10 of 13 leads and 32 of 36
    answers (25 Dec 2026); whether that holds live is what the log is for."""
    from PIL import Image
    rows=[]
    given=data.get("corners")
    for c in (given if isinstance(given,list) else [])[:60]:
        try:
            if type(c["t"]) not in (int,float) or len(c["jpg"])>20000:
                continue
            picture=Image.open(io.BytesIO(base64.b64decode(c["jpg"],validate=True)))
            if picture.size!=(64,64):
                continue
            rows.append((c["t"],*corner_colours(picture),c["jpg"]))
        except (ValueError,TypeError,KeyError,OSError,binascii.Error):
            continue
    w,h=capture.size
    box=(round(PILL_CORNER[0]*w),round(PILL_CORNER[1]*h),round(PILL_CORNER[2]*w),round(PILL_CORNER[3]*h))
    rows.append((data["captured_at"],*corner_colours(capture.crop(box)),None))
    folder=Path(output)/"advisor-frames"
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/"corners.jsonl").open("a",encoding="utf-8") as stream:
        for t,yellow,purple,jpg in rows:
            stream.write(json.dumps({"time":round(t,3),"run_id":run_id,"yellow":yellow,"purple":purple,
                                     **({"jpg":jpg} if jpg else {})})+"\n")


def keep_watching(output,session,image,result,data,run_id,received):
    """After the Advisor's answer has been sent: keep the frame, its reading
    and how long each part took, and write the session report after a match."""
    done=time.time()
    # wait: capture in Chrome until the bridge had the frame; read: the bridge.
    result={**result,"wait":round(received-data["captured_at"],2),"read":round(done-received,2)}
    capture=getattr(getattr(session,"reader",None),"capture",None)
    try:
        image.save(output/"latest-canvas.png",compress_level=1)
        keep_advisor_frame(output,image if capture is None else capture,result,data["sequence"],run_id)
        with (output/"receipts.jsonl").open("a",encoding="utf-8") as stream:
            stream.write(json.dumps({"time":done,**result})+"\n")
        if "match ended" not in result.get("status",""):
            keep_corners(output,image if capture is None else capture,data,run_id)
    except OSError:
        pass
    ended="match ended" in result.get("status","")
    if ended and not getattr(session,"_reported",True):
        from .session_report import write
        write(output)
    session._reported=ended


IDLE_FULL_READ=30            # seconds between full readings of a still end screen
IDLE_REPLY=1.2


def still_ended(session,image):
    """The answer to a result screen that has not changed since it was last
    read in full, else None. Left open for 80 minutes (24 Dec 2026) it was read
    2,436 times, on three processor cores, and its frames pushed two thirds of
    the saved ones, whole matches, out of advisor-frames. Its small movements
    change up to 1.1% of the points by more than 25; any new screen far more."""
    import numpy as np
    session._still=np.asarray(image.convert("L").resize((160,90)),np.int16)
    got=getattr(session,"_ended_screen",None)
    if got is None or time.time()-got[1]>=IDLE_FULL_READ:
        return None
    if (np.abs(session._still-got[0])>25).mean()>.02:
        return None
    return dict(got[2])


def note_ended(session,result):
    """After a full reading: remember the screen while the match is over."""
    ended="match ended" in result.get("status","")
    session._ended_screen=(session._still,time.time(),dict(result)) if ended else None


def warm_up(ocr):
    """One read through both text models: a server's first cost it 0.7 s more."""
    from PIL import Image, ImageDraw
    image=Image.new("RGB",(640,360))
    ImageDraw.Draw(image).text((40,40),"ROUND 1 / 4",fill="white",font_size=40)
    ocr.text(image,(0,0,1,1))
    ocr.number(image,(0,0,1,1),fallback=False)


def play_first():
    """A notch above normal priority: with the game keeping the processor busy
    a first board took a third longer (23 Dec 2026). Not "high", which gained nothing more."""
    import sys
    if sys.platform!="win32":
        return
    import ctypes
    kernel=ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype=ctypes.c_void_p
    kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()),0x8000)     # ABOVE_NORMAL


def serve(host="127.0.0.1",port=8876,execute=False,output="local",session_factory=VisionSession,reuse_token=False):
    if host!="127.0.0.1":
        raise ValueError("Bridge must bind to 127.0.0.1")
    output=Path(output)
    output.mkdir(parents=True,exist_ok=True)
    token=secrets.token_urlsafe(32)
    if reuse_token:
        token=(output/"pairing-token.txt").read_text(encoding="utf-8").strip()
        import re
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}",token):
            raise ValueError("Existing pairing token is invalid")
    (output/"pairing-token.txt").write_text(token,encoding="utf-8")
    if session_factory is VisionSession:
        # Whole-match planning runs leaf rollouts on every spare CPU core.
        import os
        from .planner import enable_parallel
        workers=enable_parallel(int(os.environ.get("UR_AGENT_WORKERS","0") or 0) or None)
        print(f"Planner: {workers} CPU worker(s)",flush=True)
    sessions={}
    stopped=set()
    sequences={}
    expected_host=f"127.0.0.1:{port}"
    from .engine import ENGINE_REVISION
    shared_ocr=None
    shared_catalog=None
    if session_factory is VisionSession:
        from .vision import LocalOCR, Catalog
        from PIL import Image
        # Four threads and the priority below: a first board took 2.0 s instead
        # of 3.8 with 10 of 12 processor threads busy, 2.1 for 2.6 with none.
        shared_ocr=LocalOCR(threads=4)
        warm_up(shared_ocr)
        play_first()
        shared_catalog=Catalog(allow_star_fallback=True)

    def frame_waiting():
        import select
        return bool(select.select([server.socket],[],[],0)[0])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass  # Never log Authorization headers or pairing tokens.

        def send(self,status,data):
            payload=json.dumps(data).encode()
            self.send_response(status)
            origin=self.headers.get("Origin","")
            if origin.startswith("chrome-extension://"):
                self.send_header("Access-Control-Allow-Origin",origin)
                self.send_header("Vary","Origin")
            self.send_header("Content-Type","application/json")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_OPTIONS(self):
            if self.headers.get("Host")!=expected_host or not self.headers.get("Origin","").startswith("chrome-extension://"):
                return self.send(403,{"error":"Origin is not an extension"})
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin",self.headers["Origin"])
            self.send_header("Access-Control-Allow-Methods","POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers","Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Private-Network","true")
            self.end_headers()

        def do_GET(self):
            if self.headers.get("Host")!=expected_host:
                return self.send(403,{"error":"Invalid host"})
            if self.path=="/calibrate":
                return self.send(200,{"points":load_calibration(output/"calibration.json")})
            self.send(200 if self.path=="/health" else 404,
                      {"service":"urban-rivals-local-bridge","execute_enabled":execute,"engine_revision":ENGINE_REVISION,"modes":list(VALID_MODES)})

        def do_POST(self):
            if self.headers.get("Host")!=expected_host:
                return self.send(403,{"error":"Invalid host"})
            authorization=self.headers.get("Authorization","")
            if not secrets.compare_digest(authorization,"Bearer "+token):
                return self.send(401,{"error":"Invalid local pairing token"})
            origin=self.headers.get("Origin","")
            if origin and not origin.startswith("chrome-extension://"):
                return self.send(403,{"error":"Website origins cannot control the bridge"})
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=MAX_BODY:
                    raise ValueError("Frame is missing or too large")
                data=json.loads(self.rfile.read(length))
                if not isinstance(data,dict):
                    raise ValueError("Expected a JSON object")
                if self.path=="/ready":
                    with (output/"receipts.jsonl").open("a",encoding="utf-8") as stream:
                        stream.write(json.dumps({"time":time.time(),"event":"ready",
                            "requested_execute":data.get("execute"),"server_execute":execute,
                            "engine_revision":ENGINE_REVISION})+"\n")
                    return self.send(200,{"execute_enabled":execute,"capture":"visible-tab-v1","engine_revision":ENGINE_REVISION})
                if self.path=="/shutdown":
                    self.send(200,{"status":"Bridge shutting down"})
                    from threading import Thread
                    Thread(target=server.shutdown,daemon=True).start()
                    return
                if self.path=="/stop":
                    run_id=data.get("run_id")
                    if isinstance(run_id,str):
                        stopped.add(run_id)
                        sessions.pop(run_id,None)
                    return self.send(200,{"status":"Stopped"})
                if self.path=="/flag":
                    folder=save_flag(output,data.get("note",""))
                    return self.send(200,{"status":f"Flagged: saved {len(FLAG_FRAMES)} frames","folder":folder.name})
                if self.path=="/calibrate":
                    points=save_calibration(output/"calibration.json",data)
                    return self.send(200,{"status":"Calibration saved","points":points})
                if self.path!="/step":
                    return self.send(404,{"error":"Unknown endpoint"})
                validate_frame(data)
                run_id=data["run_id"]
                if run_id in stopped:
                    raise ValueError("Run stopped; click Start to create a new run")
                if data["sequence"]<=sequences.get(run_id,0):
                    raise ValueError("Duplicate or out-of-order frame")
                sequences[run_id]=data["sequence"]
                if run_id not in sessions:
                    is_exec = execute and data["execute"]
                    is_advisor = bool(data.get("advisor", False)) and not is_exec
                    if sessions and is_advisor and not any(getattr(s,"execute",False) for s in sessions.values()):
                        # The extension restarted its Advisor run (a frame
                        # timed out): the old run can never click, drop it.
                        for old in list(sessions):
                            stopped.add(old)
                            sessions.pop(old,None)
                    if sessions:
                        raise ValueError("Stop the previous run before starting another")
                    if session_factory is VisionSession and not is_exec and not is_advisor:
                        from types import SimpleNamespace
                        sessions[run_id]=SimpleNamespace(execute=False, advisor=False)
                    elif shared_ocr is not None:
                        from .vision import CanvasReader
                        # The Advisor never clicks: it also reads the newer
                        # bottom-round layout. Auto-Play keeps the reference reader.
                        if is_advisor:
                            from .vod import AdvisorReader as reader_class
                        else:
                            reader_class=CanvasReader
                        sessions[run_id]=session_factory(reader=reader_class(ocr=shared_ocr,catalog=shared_catalog),execute=is_exec,mode=data["mode"],advisor=is_advisor,
                                                          **({"calibration":load_saved_calibration(output/"calibration.json"),
                                                              "recorder":MatchRecorder(output/"matches.jsonl"),
                                                              "players":PlayerBook(output)}
                                                             if session_factory is VisionSession else {}))
                    else:
                        if session_factory is VisionSession:
                            sessions[run_id]=session_factory(execute=is_exec,mode=data["mode"],advisor=is_advisor)
                        else:
                            sessions[run_id]=session_factory(execute=is_exec)
                session=sessions[run_id]
                if session.execute!=(execute and data["execute"]):
                    raise ValueError("Cannot change inspect/execute mode mid-run")
                from PIL import Image
                Image.MAX_IMAGE_PIXELS=12_000_000
                raw=base64.b64decode(data.get("png",""),validate=True)
                if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Expected a PNG canvas capture")
                image=Image.open(io.BytesIO(raw))
                if image.width>8192 or image.height>4608 or image.width*image.height>12_000_000:
                    raise ValueError("Viewport screenshot is too large")
                image=crop_viewport(image,data.get("geometry"))
                w,h=image.size
                if not 640<=w<=4096 or not 320<=h<=2304 or not 1.7<=w/h<=1.85:
                    raise ValueError("Unexpected canvas size/aspect ratio; stop and recalibrate")
                reader=getattr(session,"reader",None)
                if reader is not None and hasattr(reader,"set_canvas_css_width"):
                    reader.set_canvas_css_width(data.get("geometry",{}).get("width",image.width))
                if reader is not None and hasattr(reader,"capture"):
                    # Readers of the newer layouts read small HUD digits off
                    # the full-size capture (vod.AdvisorReader).
                    reader.capture=image.convert("RGB")
                image=image.convert("RGB").resize((1318,744))
                watching=getattr(session,"advisor",False) and not session.execute
                if not watching:
                    image.save(output/"latest-canvas.png")
                RECENT_FRAMES.append((data["sequence"],image))
                FLAG_FRAMES.append((data["sequence"],image))
                (output/"latest-geometry.json").write_text(json.dumps(data.get("geometry")),encoding="utf-8")
                if session.execute and data.get("focus_resumed"):
                    session.reset_stability()
                received=time.time()
                if watching:
                    missed=data["captured_at"]-getattr(session,"_last_picture",data["captured_at"])
                    session._last_picture=data["captured_at"]
                    if missed>PAUSE_SECONDS and hasattr(session,"pictures_missed"):
                        session.pictures_missed(missed)
                still=still_ended(session,image) if watching else None
                if still is not None:
                    # As often as before, without the reading.
                    time.sleep(IDLE_REPLY)
                    still.update({"sequence":data["sequence"],"run_id":run_id})
                    self.send(200,still)
                    return
                result=(session.step(image) if (session.execute or getattr(session,"advisor",False)) else
                        {"status":"Canvas captured locally; inspect offline without a turn timer", "action":None,"stop":True})
                # OCR/search may have taken too long. A late action is never sent.
                elapsed=time.time()-data["captured_at"]
                if result.get("action") is not None and elapsed>20:
                    raise RecognitionError("OCR/search exceeded the 20-second frame deadline")
                if elapsed>25:
                    raise RecognitionError("OCR/search exceeded the 25-second frame deadline")
                result.update({"sequence":data["sequence"],"run_id":run_id})
                FLAG_RESULTS.append({"time":time.time(),**result})
                if watching:
                    note_ended(session,{k:v for k,v in result.items() if k not in ("sequence","run_id")})
                if watching and not result.get("stop"):
                    # The advice goes out first: saving the frame took a fifth
                    # of a second of every reading. Nothing below may answer again.
                    self.send(200,result)
                    try:
                        keep_watching(output,session,image,result,data,run_id,received)
                        if hasattr(session,"note_opponent") and not frame_waiting():
                            session.note_opponent(image)
                        if result["status"].startswith("Waiting") and hasattr(session,"look_ahead"):
                            session.look_ahead(image,frame_waiting)
                    except Exception:
                        pass
                    return
                with (output/"receipts.jsonl").open("a",encoding="utf-8") as stream:
                    stream.write(json.dumps({"time":time.time(),**result})+"\n")
                if result.get("stop"):
                    stopped.add(run_id)
                    sessions.pop(run_id,None)
                self.send(200,result)
            except (ValueError,TypeError,KeyError,OSError,binascii.Error) as error:
                save_failure_frames(output,data.get("run_id") if isinstance(locals().get("data"),dict) else None,error)
                run_id=data.get("run_id") if isinstance(locals().get("data"),dict) else None
                if run_id:
                    stopped.add(run_id)
                    sessions.pop(run_id,None)
                result={"error":str(error),"stop":True}
                try:
                    with (output/"receipts.jsonl").open("a",encoding="utf-8") as stream:
                        stream.write(json.dumps({"time":time.time(),"run_id":run_id,**result})+"\n")
                except OSError:
                    pass
                self.send(422,result)
            except Exception as error:
                # Unexpected OCR/runtime errors must also stop, never trigger a retry.
                save_failure_frames(output,data.get("run_id") if isinstance(locals().get("data"),dict) else None,error)
                if isinstance(locals().get("data"),dict):
                    stopped.add(data.get("run_id"))
                    sessions.pop(data.get("run_id"),None)
                self.send(500,{"error":f"Local OCR/runtime failed: {type(error).__name__}","stop":True})

    server=HTTPServer((host,port),Handler)
    server.timeout=1
    print(f"Local OCR bridge: http://{expected_host}",flush=True)
    print(f"Pairing token saved locally: {(output/'pairing-token.txt').resolve()}",flush=True)
    print(f"Mode: {'execution permitted; extension must also opt in' if execute else 'INSPECT ONLY; no clicks'}",flush=True)
    try:
        server.serve_forever(poll_interval=.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
