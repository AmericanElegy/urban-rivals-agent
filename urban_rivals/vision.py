"""Local OCR of a cropped Unity canvas. No game API or cloud model is used."""
import difflib
from dataclasses import dataclass, replace
from pathlib import Path
import json
import re
import threading
import uuid
import time
import unicodedata
from types import SimpleNamespace
from .engine import Card, Move, Player, State, final_value, parse_effect, resolve, tie_value
from .solver import advise
from .star_catalog import StarCatalog
from .mode_policy import recommend_move, round_outlook, VALID_MODES


_FRENCH = ((r"tour\s*de\s*l\W?\s*adversaire", "OPPONENT'S TURN"), (r"ton\s*tour", "YOUR TURN"),
           (r"(?<![a-z])tour(?=\s*\d\s*/)", "ROUND"), (r"victoire", "VICTORY"), (r"d[eé]faite", "DEFEAT"),
           (r"[eé]galit[eé]", "DRAW"),
           # OCR's zero for the O (live, 13 Dec 2026: round 1 read a frame late).
           (r"(?<![a-z])y0ur(?=\s*turn)", "YOUR"))


def english(text):
    """The French client's banner and result words in English, so one set of
    rules reads both ("TOUR 1 / 4 · TON TOUR" -> "ROUND 1 / 4 · YOUR TURN")."""
    for pattern, word in _FRENCH:
        text = re.sub(pattern, word, text, flags=re.I)
    return text


# Letters NFKD does not split into a plain letter and an accent. Dropped, "Tør"
# became "tr" and never matched the "TOR" read on screen (live, 13 Dec 2026:
# no advice whenever he led).
PLAIN_LETTERS=str.maketrans({"ø":"o","æ":"ae","œ":"oe","đ":"d","ð":"d","ł":"l","þ":"th"})


def normalize(text):
    text=unicodedata.normalize("NFKD",text.casefold().translate(PLAIN_LETTERS))
    return re.sub(r"[^a-z0-9]", "", text)


# A played card whose pillz bid is not drawn on it (see CanvasReader.grey_card).
UNREAD_SPEND=-1


# "ROUND 2/4" on the banner; its slash is also read as a one ("ROUND214", live,
# 23 Dec 2026: a complete board skipped).
ROUND_SHOWN=re.compile(r"ROUND\s*([1-4])\s*[/|1lI]\s*4",re.I)


def opponents_turn(banner):
    """"OPPONENT'S TURN" on the banner, also read "0PP0NENT'STURN" (live, 23 Dec 2026)."""
    return "pponents" in normalize(banner).replace("0","o")


class RecognitionError(ValueError):
    pass


class _RememberedOCR:
    """The OCR model, answering again from memory for pixels it has already read.

    A live board repeats itself frame after frame: card names, levels and
    numbers do not change while the player thinks, and re-reading them was
    most of each frame's time. Captures of an unchanged region still differ
    by a few levels here and there, so a region also counts as seen when no
    pixel moved by more than NOISE (a changed digit or name moves hundreds).
    The detector settings are part of the key, so a changed setting reads afresh.
    """
    LIMIT=2048
    RECENT=12    # crops kept per shape for the near-match test
    NOISE=24

    def __init__(self,model):
        from collections import OrderedDict
        self._model=model
        self._seen=OrderedDict()
        self._recent={}
        self._lock=threading.Lock()     # the numbers of a first board are read side by side

    def __getattr__(self,name):
        return getattr(self._model,name)

    def __call__(self,pixels,**options):
        import hashlib
        import numpy as np
        pixels=np.ascontiguousarray(pixels)
        detector=self._model.text_det
        setting=(pixels.shape,str(pixels.dtype),tuple(sorted(options.items())),
                 detector.limit_side_len,getattr(detector,"limit_type",None))
        key=(hashlib.blake2b(pixels.tobytes(),digest_size=16).digest(),setting)
        with self._lock:
            if key in self._seen:
                self._seen.move_to_end(key)
                return self._seen[key]
            for seen,answer in self._recent.get(setting,()):
                if int(np.abs(seen.astype(np.int16)-pixels).max())<=self.NOISE:
                    return answer
        answer=self._model(pixels,**options)
        with self._lock:
            self._seen[key]=answer
            if len(self._seen)>self.LIMIT:
                self._seen.popitem(last=False)
            recent=self._recent.setdefault(setting,[])
            recent.insert(0,(pixels.copy(),answer))
            del recent[self.RECENT:]
            if len(self._recent)>self.LIMIT:
                self._recent.pop(next(iter(self._recent)))
        return answer


class LocalOCR:
    def __init__(self,threads=2):
        """threads: per text model. The live server takes 4 (see bridge.py);
        jobs that run several at once keep 2."""
        import os
        from rapidocr_onnxruntime import RapidOCR
        # UR_OCR_CUDA=1 runs the OCR models on an NVIDIA GPU (needs the
        # onnxruntime-gpu build; VOD batches use it, live play does not).
        cuda=os.environ.get("UR_OCR_CUDA")=="1"
        if cuda:
            # The CUDA/cuDNN DLLs come from pip's nvidia-* packages, which
            # Windows does not search; onnxruntime loads them from there.
            import onnxruntime
            getattr(onnxruntime,"preload_dlls",lambda:None)()
            # onnxruntime 1.32 warns that no plugin CUDA device was found
            # even though the built-in CUDA provider is used; hide warnings.
            onnxruntime.set_default_logger_severity(3)
        self.side_by_side=2 if threads>2 else 6      # reads at once in _read_ahead
        self.model = _RememberedOCR(RapidOCR(det_use_cuda=cuda, cls_use_cuda=cuda, rec_use_cuda=cuda, intra_op_num_threads=threads, inter_op_num_threads=1, det_limit_type="min", det_limit_side_len=192))

    def text(self, image, box, minimum=.85, first_line=False, detail=False):
        import numpy as np
        from PIL import ImageOps
        w,h = image.size
        x1,y1,x2,y2 = box
        crop = image.crop((int(x1*w),int(y1*h),int(x2*w),int(y2*h)))
        if crop.width>900:
            crop = crop.resize((crop.width//2,crop.height//2))
        else:
            scale=1 if crop.width>=300 else 2
            if scale>1:
                crop = crop.resize((crop.width*scale,crop.height*scale))
        crop = ImageOps.expand(crop, border=12, fill="black")
        result, _ = self.detect(np.array(crop)[:,:,::-1].copy(),detail)
        if not result:
            return ""
        items=[item for item in result if float(item[2])>=minimum]
        if first_line and items:
            items.sort(key=lambda item: min(point[1] for point in item[0]))
            top=min(point[1] for point in items[0][0])
            height=max(point[1] for point in items[0][0])-top
            items=[item for item in items if min(point[1] for point in item[0])<top+height*.6]
            items.sort(key=lambda item: min(point[0] for point in item[0]))
        return " ".join(item[1] for item in items)

    def locate(self, image, box, minimum=.8):
        """Return [(text, score, cx, cy)] with centers normalized to the image.

        Uses the same crop/scale/padding as text(), then maps each detected
        quadrilateral back to full-canvas coordinates so callers can click it.
        """
        import numpy as np
        from PIL import ImageOps
        w,h=image.size
        x1,y1,x2,y2=box
        left,top=int(x1*w),int(y1*h)
        crop=image.crop((left,top,int(x2*w),int(y2*h)))
        factor=1.0
        if crop.width>900:
            factor=.5
        elif crop.width<300:
            factor=2.0
        if factor!=1.0:
            crop=crop.resize((max(1,int(crop.width*factor)),max(1,int(crop.height*factor))))
        pad=12
        crop=ImageOps.expand(crop,border=pad,fill="black")
        result,_=self.detect(np.array(crop)[:,:,::-1].copy(),True)
        found=[]
        for points,text,score in result or ():
            if float(score)<minimum:
                continue
            cx=sum(p[0] for p in points)/len(points)
            cy=sum(p[1] for p in points)/len(points)
            found.append((text,float(score),
                          (left+(cx-pad)/factor)/w,(top+(cy-pad)/factor)/h))
        return found

    def detect(self,pixels,detail=False):
        """Restore shared detector settings even when inference fails."""
        detector=self.model.text_det
        previous=detector.limit_side_len
        prev_type=getattr(detector,"limit_type",None)
        try:
            if detail:
                detector.limit_side_len=736
                if prev_type is not None:
                    detector.limit_type="max"
            elif prev_type is not None and pixels is not None and pixels.shape[1]>=300:
                detector.limit_type="max"
                detector.limit_side_len=736
            else:
                detector.limit_side_len=192
            # Nothing in the game is upside down, but the rotation check turned
            # "RHIZOM NOEL" into "ON NOZIH" (live, 23 Dec 2026): leave it out.
            result=self.model(pixels,use_cls=False)
            if result and result[0]:
                result=([(points,english(text),score) for points,text,score in result[0]],)+tuple(result[1:])
            return result
        finally:
            detector.limit_side_len=previous
            if prev_type is not None:
                detector.limit_type=prev_type

    def precise_text(self,image,box,minimum=.85):
        return self.text(image,box,minimum,detail=True)

    def tokens(self,image,box,minimum=.5):
        """Recognized strings with their left edge in canvas units."""
        import numpy as np
        from PIL import ImageOps
        w,h=image.size
        x1,y1,x2,y2=box
        crop=image.crop((int(x1*w),int(y1*h),int(x2*w),int(y2*h)))
        scale=.5 if crop.width>900 else 1 if crop.width>=300 else 2
        crop=crop.resize((max(1,int(crop.width*scale)),max(1,int(crop.height*scale))))
        crop=ImageOps.expand(crop,border=12,fill="black")
        result,_=self.detect(np.array(crop)[:,:,::-1].copy(),True)
        found=[]
        for points,text,score in result or ():
            if float(score)<minimum:
                continue
            left=(min(p[0] for p in points)-12)/scale
            found.append((text,x1+left/w,float(score)))
        return sorted(found,key=lambda t:t[1])

    def title(self,image,box,minimum=.8):
        return self.text(image,box,minimum,first_line=True)

    def number(self,image,box,palette="white",fallback=True):
        """fallback=False stops before the text detector, whose settings are
        shared: for reads made side by side."""
        import cv2
        import numpy as np
        from PIL import Image
        w,h=image.size
        x1,y1,x2,y2=box
        crop=image.crop((int(x1*w),int(y1*h),int(x2*w),int(y2*h))).convert("RGB")
        # Stats use white digits over colored icons. Remove those colored icons
        # before OCR rather than accepting a low-confidence guess at a digit.
        pixels=np.array(crop)
        if palette not in ("white","attack","damage","yellow"):
            raise ValueError("Unknown numeric palette")
        r,g,b=pixels.astype("float32").transpose(2,0,1)
        from PIL import ImageOps
        readings=[]
        self.last_number_evidence=readings
        masks=[]
        for threshold in (145,160,175,190,205):
            if palette=="attack":
                ink=(b>threshold)&(b>r*1.2)&(g<b*.65)&(r>g*1.2)
            elif palette=="damage":
                ink=(r>threshold)&(g<r*.65)&(b>50)&(b<r*.8)
            elif palette=="yellow":
                # Bright yellow fading to orange at the bottom of a glyph.
                ink=(r>threshold)&(g>threshold*.5)&(b<g*.6)
            else:
                ink=pixels.min(axis=2)>threshold
            white=ink.astype("uint8")*255
            count,labels,stats,_=cv2.connectedComponentsWithStats(white)
            clean=np.zeros_like(white)
            height,width=white.shape
            components=[]
            for i in range(1,count):
                x,y,cw,ch,area=stats[i]
                if (area<6 or ch<height*.22 or ch>height*.90 or cw>width*.8
                        or x==0 or y==0 or x+cw>=width or y+ch>=height
                        or cw/ch<.15):
                    continue
                components.append((i,ch,area))
            if not components:
                continue
            tallest=max(ch for _,ch,_ in components)
            largest=max(area for _,ch,area in components if ch>=tallest*.75)
            for i,ch,area in components:
                if ch>=tallest*.75 and area>=largest*.25:
                    clean[labels==i]=255
            points=cv2.findNonZero(clean)
            if points is None:
                continue
            x,y,cw,ch=cv2.boundingRect(points)
            monochrome=ImageOps.expand(Image.fromarray(clean[y:y+ch,x:x+cw]).convert("RGB"),border=6,fill="black")
            masks.append(monochrome)
            result,_=self.model(np.array(monochrome),use_det=False,use_cls=False,use_rec=True)
            if result and re.fullmatch(r"\d{1,3}",result[0][0]):
                readings.append((result[0][0],float(result[0][1])))
            value=numeric_consensus(readings)
            if value:
                return value
        # Very narrow glyphs need different context around their strokes.
        # Vary padding with the same confidence/consensus requirements.
        for monochrome in masks:
            glyph=monochrome.crop((6,6,monochrome.width-6,monochrome.height-6))
            for border in (2,4,1,8,12):
                variant=ImageOps.expand(glyph,border=border,fill="black")
                result,_=self.model(np.array(variant),use_det=False,use_cls=False,use_rec=True)
                if result and re.fullmatch(r"\d{1,3}",result[0][0]):
                    readings.append((result[0][0],float(result[0][1])))
                value=numeric_consensus(readings)
                if value:
                    return value
        for monochrome in masks if fallback else ():
            detected=self.precise_text(monochrome,(0,0,1,1),.95)
            if re.fullmatch(r"\d{1,3}",detected):
                readings.append((detected,.95))
            value=numeric_consensus(readings)
            if value:
                return value
        return ""

    def counter(self,image,box):
        # The multiplier sign can touch the first digit after video resampling.
        # Black padding keeps that clipped sign fragment from discarding the
        # entire digit component. It does not change recognition thresholds.
        from PIL import ImageOps
        w,h=image.size
        x1,y1,x2,y2=box
        # Inputs are canonical 1318x744 boards. Resampling can leave a connected
        # sign fragment; a failed primary crop needs two agreeing tighter crops.
        readings=[]
        for trim in (2,3,4):
            crop=image.crop((int(x1*w)+trim,int(y1*h),int(x2*w),int(y2*h)))
            value=self.number(ImageOps.expand(crop,3,"black"),(0,0,1,1))
            if trim==2 and value:
                return value
            if trim!=2:
                readings.append(value)
        return readings[0] if readings[0] and readings[0]==readings[1] else ""


def numeric_consensus(readings):
    """Two agreeing reads, including a high-score read; conflicts abstain.

    OCR scores are model scores, not calibrated probabilities of correctness.
    """
    high={text for text,score in readings if score>=.95}
    if len(high)!=1:
        return ""
    value=next(iter(high))
    return value if sum(text==value and score>=.85 for text,score in readings)>=2 else ""


def parse_timer(text):
    """Accept only the isolated training move clock, at most 2:59."""
    match=re.fullmatch(r"\s*(0?[0-2]):([0-5]\d)\s*",text)
    return int(match[1])*60+int(match[2]) if match else None


class Catalog:
    def __init__(self, path=None, allow_star_fallback=False):
        path = Path(path) if path else Path(__file__).parent / "data" / "training_cards.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != "urban-rivals/cards/v1":
            raise ValueError("Unknown catalog schema")
        self.entries = {}
        self.evolutions = {}
        self.allow_star_fallback = allow_star_fallback
        self.star_catalog = StarCatalog() if (allow_star_fallback and path.name == "training_cards.json") else None
        for raw in data["cards"]:
            raw = dict(raw)
            day_only = raw.pop("day_only",False)
            for field in ("ability","bonus"):
                raw[field] = parse_effect(raw.get(field,""))
            card = Card(**raw)
            if self.star_catalog is not None:
                # Its text for the same printed card is the newer one: rebalanced
                # levels, clan lists without typos, what a "Day:" does at night.
                same = [e.card for e in self.star_catalog.evolutions(card.name)
                        if (e.power,e.damage,e.level)==(card.power,card.damage,card.stars)]
                card = same[-1] if same else card
            key = normalize(card.name)
            identity=(key,card.power,card.damage,card.stars)
            if identity in self.evolutions:
                raise ValueError("Duplicate or conflicting catalog evolution")
            self.evolutions[identity]=(card,day_only)
            # Existing manifests name a documented reference evolution. Live
            # recognition always passes observed stats to select an exact level.
            self.entries.setdefault(key,(card,day_only))

    def identify(self,text,day,stats=None):
        key=normalize(text)
        matches=([self.evolutions[(key,*stats)]] if (key,*stats) in self.evolutions else []) if stats is not None else [entry for name,entry in self.entries.items() if key==name]
        if len(matches) != 1:
            if self.star_catalog is not None:
                p, d, s = stats if stats is not None else (None, None, None)
                evo = self.star_catalog.resolve(text, stars=s, power=p, damage=d)
                if evo is not None:
                    return evo.card
                if p is not None and d is not None and text.strip():
                    return Card(name=text.strip(), power=p, damage=d, stars=s or 1, clan="Unknown")
            from .reference_database import lookup_reference
            reference=lookup_reference(text)
            if reference["official_maximum_levels"]:
                raise RecognitionError(f"Known reference card {text!r}, observed stats {stats}: this evolution/mechanic is not validated for live execution; use the reference command for source facts")
            raise RecognitionError(f"Unknown or ambiguous card name: {text!r}; add its verified evolution to the catalog")
        card, day_only = matches[0]
        if day_only and day is not True:
            raise RecognitionError(f"{card.name}: only the observed Day bonus is cataloged")
        return card


# Reference stake-panel click centers measured on a 1318x744 canvas at
# hud_scale 1.0. Live layouts shift with browser size, so these are only the
# last resort; text located on the current frame always wins.
STAKE_TEXT_DEFAULTS={"min":(.578,.513),"max":(.874,.513),"confirm":(.722,.675)}
STAKE_ICON_DEFAULTS={"plus":(.874,.442)}
STAKE_SEARCH_BOX=(.45,.30,1.0,.80)
CALIBRATION_KEYS={"plus":"pillz_plus","minus":"pillz_minus","fury":"fury_btn","confirm":"confirm_btn"}


def _stake_label(text):
    norm=normalize(text)
    if norm in ("min","max"):
        return norm
    if norm.startswith("confirm"):
        return "confirm"
    if "fury" in norm and len(norm)<=12:
        return "fury"
    return None


def _fit_axis(pairs):
    """Least-squares a*default+b from (default, observed) pairs.

    One anchor, or anchors sharing a default coordinate, give translation only.
    An implausible scale also falls back to translation.
    """
    if not pairs:
        return 1.0,0.0
    defaults=[d for d,_ in pairs]
    observed=[o for _,o in pairs]
    md=sum(defaults)/len(defaults)
    mo=sum(observed)/len(observed)
    spread=sum((d-md)**2 for d in defaults)
    if spread>1e-6:
        a=sum((d-md)*(o-mo) for d,o in pairs)/spread
        if .5<=a<=1.5:
            return a,mo-a*md
    return 1.0,mo-md


def stake_layout(found,calibration=None):
    """Choose click targets for the open stake panel.

    found: [(text, score, cx, cy)] from LocalOCR.locate on the current frame.
    Priority per target: text located now > saved calibration > the reference
    layout moved by the offset/scale measured from whichever anchors were found.
    Returns {target: (x, y)} plus "_source": {target: "text"|"calibration"|"layout"|"default"}.
    """
    hits={}
    ambiguous=set()
    for text,score,cx,cy in found:
        label=_stake_label(text)
        if label is None:
            continue
        if label in hits:
            ambiguous.add(label)
        hits[label]=(cx,cy)
    for label in ambiguous:
        hits.pop(label,None)
    anchors=[(STAKE_TEXT_DEFAULTS[k],hits[k]) for k in STAKE_TEXT_DEFAULTS if k in hits]
    ax,bx=_fit_axis([(d[0],o[0]) for d,o in anchors])
    ay,by=_fit_axis([(d[1],o[1]) for d,o in anchors])
    moved="layout" if anchors else "default"
    def project(point):
        return (min(1.0,max(0.0,ax*point[0]+bx)),min(1.0,max(0.0,ay*point[1]+by)))
    layout={}
    source={}
    for key,point in {**STAKE_TEXT_DEFAULTS,**STAKE_ICON_DEFAULTS,"fury":None,"minus":None}.items():
        cal_key=CALIBRATION_KEYS.get(key)
        if key in hits:
            layout[key],source[key]=hits[key],"text"
        elif calibration and cal_key in calibration:
            pt=calibration[cal_key]
            layout[key],source[key]=(float(pt["x"]),float(pt["y"])),"calibration"
        elif point is not None:
            layout[key],source[key]=project(point),moved
    layout["_source"]=source
    return layout


def board_summary(state,observed=None):
    """Compact record of what was read, so odd advice can be checked later."""
    return {"round":state.round,"leader":state.leader,"observed":observed,"day":state.day,
            "players":[{"life":p.life,"pillz":p.pillz,"used":list(p.used),
                        "effects":[[e.kind,e.life,e.pillz] for e in p.effects],
                        "hand":[f"{c.name} {c.power}/{c.damage} {c.stars}* {c.clan}"
                                + ("" if c.ability or c.bonus else " (no modeled text)")
                                for c in p.hand]} for p in state.players]}


@dataclass(frozen=True)
class Board:
    state: State
    observed_card: int | None
    seconds_left: int
    spent: tuple[tuple[int | None, ...], ...]
    # Sides whose bid of the round just played no label gave: worked out as the
    # only one that fits, or left unread because its label contradicts that.
    inferred: tuple[int, ...] = ()
    doubtful: tuple[int, ...] = ()
    # (shown, real): our pillz where a bug of the game hides a refund.
    bar_lags: tuple[int, int] | None = None


class CanvasReader:
    CENTERS=(.221,.406,.591,.776)
    SELECTED_DROP=.017
    # (name, overlay, stats, stars) y of our row, then the opponent's.
    CARD_ROWS=((.54,.65,.80,.785),(.09,.20,.35,.335))
    PANEL_ATTACK=(.55,.55,.635,.64)
    PANEL_DAMAGE=(.74,.55,.815,.64)
    RESOURCE_BOXES=(
        ("our_life",(.76,.90,.81,.99),"right","bottom"),
        ("opponent_life",(.22,0,.275,.08),"left","top"),
        ("our_pillz",(.68,.90,.735,.99),"right","bottom"),
        ("opponent_pillz",(.30,0,.35,.08),"left","top"))

    def set_canvas_css_width(self,width):
        import math
        if type(width) not in (int,float) or not math.isfinite(width) or not 640<=width<=4096:
            raise RecognitionError("Uncalibrated canvas CSS width")
        self.hud_scale=1318/width

    def hud_box(self,box,x_anchor="center",y_anchor="center"):
        scale=getattr(self,"hud_scale",1.0)
        anchors={"left":0,"top":0,"center":.5,"right":1,"bottom":1}
        ax,ay=anchors[x_anchor],anchors[y_anchor]
        x1,y1,x2,y2=box
        return (ax+(x1-ax)*scale,ay+(y1-ay)*scale,
                ax+(x2-ax)*scale,ay+(y2-ay)*scale)

    def turn_seconds(self,image):
        box=(.64,.46,.73,.54)
        seconds=parse_timer(self.precise_text(image,self.hud_box(box),.8))
        if seconds is None and getattr(self,"hud_scale",1.0)!=1.0:
            # Unity can retain its reference HUD after the browser is resized.
            # Select that observed layout only from a complete timer. All card,
            # resource and receipt checks still run before an action is allowed.
            reference=parse_timer(self.precise_text(image,box,.8))
            if reference is not None:
                self.hud_scale=1.0
                return reference
        if seconds is None:
            wider=parse_timer(self.precise_text(image,(.60,.46,.74,.55),.8))
            if wider is not None:
                if getattr(self,"hud_scale",1.0)!=1.0:
                    self.hud_scale=1.0
                return wider
        return seconds

    # The result screen's final lives, at the right of each player's row: ours
    # on the top row whether we won or lost (the gold frame marks the winner).
    RESULT_LIVES=((.85,.33,.93,.45),(.85,.62,.93,.75))

    def opponent_name(self,image):
        """("PLAYER7Z", "their club"): the opponent as the match screen names them
        top left, or None. The club may be missing. Same name on every frame
        of 39 of 40 matches of 26 Dec 2026."""
        import numpy as np
        detect=getattr(self.ocr,"detect",None)
        if detect is None or not hasattr(image,"crop"):
            return None
        w,h=image.size
        crop=image.crop((int(.048*w),int(.022*h),int(.165*w),int(.115*h))).convert("RGB")
        crop=crop.resize((crop.width*3,crop.height*3))
        found,_=detect(np.array(crop)[:,:,::-1].copy(),False)
        lines=sorted((min(p[1] for p in box)/crop.height,str(text).strip()) for box,text,score in (found or [])
                     if float(score)>=.75)
        if not lines or lines[0][0]>.45 or len(re.sub(r"\W|_","",lines[0][1]))<2:
            return None
        return lines[0][1],lines[1][1] if len(lines)>1 else ""

    def opponent_rank(self,image):
        """("Titan", 157): the title and level the result screen prints under
        the opponent's name, or None. The name is read elsewhere (opponent_name).
        Read right on 23 of 25 result screens of 24 Dec 2026; the other two
        were covered."""
        import numpy as np
        detect=getattr(self.ocr,"detect",None)
        if detect is None or not hasattr(image,"crop"):
            return None
        w,h=image.size
        crop=image.crop((int(.515*w),int(.695*h),int(.72*w),int(.75*h))).convert("RGB")
        crop=crop.resize((crop.width*3,crop.height*3))
        found,_=detect(np.array(crop)[:,:,::-1].copy(),False)
        ranks={(m[1],int(m[2])) for _,text,score in (found or []) if float(score)>=.85
               for m in [re.match(r"\s*([A-Z][a-z]{2,})\W{1,5}[LI][Vv]\W{0,2}([1-9]\d{0,3})(?!\d)",str(text))] if m}
        return ranks.pop() if len(ranks)==1 else None

    def result_lives(self,image):
        """(our life, their life) as the result screen prints them, or None.
        Each number is read three times larger (at its own size a lone "0"
        was missed or read "1", live 21 Dec 2026) and must be the row's only
        1-2 digit word there; the digit reader, which reads the loser's white
        number, must not disagree."""
        import numpy as np
        from PIL import ImageOps
        lives=[]
        for box in self.RESULT_LIVES:
            seen=set()
            detect=getattr(self.ocr,"detect",None)
            if detect is not None and hasattr(image,"crop"):
                w,h=image.size
                crop=image.crop((int(box[0]*w),int(box[1]*h),int(box[2]*w),int(box[3]*h))).convert("RGB")
                crop=ImageOps.expand(crop.resize((crop.width*3,crop.height*3)),border=20,fill="black")
                found,_=detect(np.array(crop)[:,:,::-1].copy(),False)
                words=[str(t).strip() for _,t,c in (found or []) if float(c)>=.9]
                digits=[t for t in words if re.fullmatch(r"\d{1,2}",t)]
                if len(digits)>1:
                    return None
                seen.update(int(t) for t in digits)
            try:
                seen.add(self.number(image,box))
            except RecognitionError:
                pass
            if len(seen)!=1:
                return None
            lives.append(seen.pop())
        return tuple(lives)

    # The board grows with the window, the browser client's HUD does not: its
    # heart is 17 pixels wide at any size from 1318 up. Offsets of the heart's
    # centre from their (top) and our (bottom) edge, in heart widths.
    HEART=17
    HEART_EDGE={"opponent":1.6,"our":1.76}

    def _hud_source(self,image):
        capture=getattr(self,"capture",None)
        if (capture is not None and capture.width>=image.width
                and abs(capture.width/capture.height-image.width/image.height)<.02):
            return capture
        return image

    def _hud_zoom(self,image):
        """How large the HUD is drawn against the size it is read at (1 on a
        1318-wide window, .75 on a 1767-wide one, where nothing was read from
        the resize to the end of the match, live 23 Dec 2026). Measured on both
        players' hearts, which must agree; else as last seen in this window."""
        cached=getattr(self,"_zoom_cache",None)
        if cached and cached[0] is image:
            return cached[1]
        import cv2
        import numpy as np
        source=self._hud_source(image)
        frame=np.asarray(source.convert("RGB")).astype(int)
        H,W=frame.shape[:2]
        r,g,b=frame[...,0],frame[...,1],frame[...,2]
        red_or_lit=(((r>190)&(g<70)&(b<80))|((r<80)&(g>130)&(g<185)&(b>235))
                    |((g>190)&(r<120)&(b<90))).astype(np.uint8)
        full=self.HEART*W/1318
        widths=[]
        for side,x1,x2,y1,y2 in (("opponent",.05,.5,0,.09),("our",.5,.95,.91,1)):
            part=red_or_lit[int(y1*H):int(y2*H),int(x1*W):int(x2*W)]
            _,_,stats,_=cv2.connectedComponentsWithStats(part)
            found=[]
            for x,y,w,h,area in stats[1:]:
                if not (.3*full<=w<=1.4*full and .7*w<=h<=1.15*w and area>=.62*w*h):
                    continue
                centre=int(y1*H)+y+h/2
                edge=centre if side=="opponent" else H-centre
                if abs(edge/w-self.HEART_EDGE[side])<=.45:
                    found.append(w)
            if len(found)==1:
                widths.append(found[0])
        seen=getattr(self,"_zoom_seen",None)
        zoom=seen[1] if seen and seen[0]==source.size else 1.0
        self._hearts_shown=len(widths)==2 and max(widths)<=1.2*min(widths)
        if self._hearts_shown:
            zoom=max(widths)/full
            if abs(zoom-1)<=.07:
                zoom=1.0
            self._zoom_seen=(source.size,zoom)
        self._zoom_cache=(image,zoom)
        return zoom

    def match_hud(self,image):
        """Both players' life hearts stand where the browser client draws them:
        a match is on, whatever the banner says."""
        self._hud_zoom(image)
        return self._hearts_shown

    def _hud_at_reading_size(self,image,zoom):
        """The frame with its HUD corners (theirs top left, the clock top
        right, ours bottom right) redrawn at the size they are read at."""
        from PIL import Image
        cached=getattr(self,"_hud_cache",None)
        if cached and cached[0] is image:
            return cached[1]
        source=self._hud_source(image)
        W,H=source.size
        w,h=image.size
        drawn=image.convert("RGB").copy()
        for x1,x2,y1,y2,ax,ay in ((0,.5,0,.1,0,0),(.5,1,0,.1,1,0),(.5,1,.9,1,1,1)):
            box=((ax+(x1-ax)*zoom)*W,(ay+(y1-ay)*zoom)*H,(ax+(x2-ax)*zoom)*W,(ay+(y2-ay)*zoom)*H)
            if box[0]<0 or box[1]<0 or box[2]>W or box[3]>H:
                continue
            left,top=round(x1*w),round(y1*h)
            size=(round(x2*w)-left,round(y2*h)-top)
            drawn.paste(source.resize(size,Image.BICUBIC,box=box).convert("RGB"),(left,top))
        self._hud_cache=(image,drawn)
        return drawn

    def read_resources(self,image):
        if self.GREY_PLAYED and hasattr(image,"convert"):
            zoom=self._hud_zoom(image)
            if zoom!=1:
                # The boxes below would cut or miss numbers of another size.
                located=self._located_resources(self._hud_at_reading_size(image,zoom))
                if located is not None:
                    return located
                if zoom<1:
                    raise RecognitionError(f"Life and pillz are unreadable (HUD at {zoom:.2f} of its usual size)")
                # The larger HUD of the older client: as it always was read.
        if self.GREY_PLAYED or getattr(self,"_icons_hud",False):
            # This window has the Dec 2026 HUD: the reference boxes miss it
            # every frame, and failing through them cost ~2 s a frame. On the
            # first frame of a run they can also cut "14" to "1", and then be
            # believed all match (live, 27 Dec 2026: 3% shown for a fair start).
            located=self._located_resources(image)
            if located is not None:
                return located
        try:
            return self._read_resources(image,0)
        except RecognitionError as error:
            failure=error
        # Before guessing a shift: on the Dec 2026 HUD a shifted box can cut
        # "12" to "1" (live, 12 Dec 2026: 12 pillz advised on as 1).
        located=self._located_resources(image)
        if located is not None:
            self._icons_hud=True
            return located
        # A running-effect badge (e.g. "+1 HEAL - MAX 15") shifts a player's
        # resource pair sideways. Locate the pair from a recognized number and
        # require both shifted counters to read before accepting the shift.
        for shift in self._resource_shifts(image):
            try:
                return self._read_resources(image,shift)
            except RecognitionError:
                continue
        raise failure

    @staticmethod
    def _whiten_lit(frame):
        """The frame with lit HUD colours (green or blue) drawn white and
        everything else darkened, for numbers the digit reader misses."""
        import numpy as np
        from PIL import Image
        r,g,b=frame[...,0],frame[...,1],frame[...,2]
        lit=((g>150)&(r<150)&(b<120))|((r<80)&(g>130)&(g<185)&(b>235))
        out=(frame*.3).astype(np.uint8)
        out[lit]=255
        return Image.fromarray(out)

    def _located_resources(self,image):
        """The browser client of Dec 2026 draws both resource pairs further
        left than the reference boxes (our life "14" starts at .734, its box
        at .76). Find each pair's icons by colour instead (the red heart, the
        purple half of the pillz capsule) and read the number just right of
        each: theirs in the top-left HUD, ours in the bottom-right one. Each
        icon must be found exactly once."""
        import numpy as np
        try:
            import cv2
        except ImportError:
            return None
        if not hasattr(image,"convert"):
            return None
        frame=np.asarray(image.convert("RGB")).astype(int)
        if frame.ndim!=3:
            return None
        H,W=frame.shape[:2]
        r,g,b=frame[...,0],frame[...,1],frame[...,2]
        # A heart is red, or flat blue (#2e9bff) or green (~#3fee20) while
        # that side's HUD is lit; a lit capsule is all green, or two deeper
        # blues than its digits (their Dope, live 28 Dec 2026: round 4 without
        # advice).
        lit_green=(g>190)&(r<120)&(b<90)
        lit_blue=(r<50)&(g>40)&(g<148)&(b>205)
        masks={"life":((r>190)&(g<70)&(b<80))|((r<80)&(g>130)&(g<185)&(b>235))|lit_green,
               "pillz":((r>120)&(b>150)&(g<90))|lit_blue|lit_green}
        # (side, x range, icon centre y range, number box y range)
        rows={"opponent":((.1,.5),(.02,.055),(.005,.075)),"our":((.5,.85),(.94,.98),(.915,.99))}
        resources={}
        whitened=None
        def wider(x,y,w,h):
            # A lit capsule glows whole, not only its purple half: 14 x 15
            # (live, 27 Dec 2026: a round without advice). Digits are 17 or more
            # tall.
            return 2 if max(lit[y:y+h,x:x+w].sum() for lit in (lit_green,lit_blue))*5>2*w*h else 0
        self.green_hud=set()    # sides (0 ours, 1 theirs) whose heart is lit green
        for side,((x1,x2),(cy1,cy2),(ny1,ny2)) in rows.items():
            heart=None
            for kind,mask in masks.items():
                part=np.zeros((H,W),np.uint8)
                rows_=slice(max(0,int(cy1*H)-12),int(cy2*H)+12)
                cols=slice(int(x1*W),int(x2*W))
                part[rows_,cols]=mask[rows_,cols]
                _,_,stats,_=cv2.connectedComponentsWithStats(part)
                size=((12,22),(120,330)) if kind=="life" else ((5,13),(25,110))
                icons=[(x,y,w,h) for x,y,w,h,area in stats[1:]
                       if size[0][0]*H/744<=w<=(size[0][1]+wider(x,y,w,h))*H/744
                       and size[0][0]*H/744<=h<=(size[0][1]+wider(x,y,w,h))*H/744
                       and size[1][0]*(H/744)**2<=area<=(size[1][1]+20*wider(x,y,w,h))*(H/744)**2
                       and cy1<=(y+h/2)/H<=cy2
                       # A lit HUD draws its digits in the same colour; they
                       # are taller than wide and hollow, the heart is not
                       # (hearts fill .71-.77 of their box, digits .38-.56).
                       and (kind!="life" or (h<=1.15*w and area>=.62*w*h))]
                if kind=="pillz" and heart is not None:
                    # Their capsule is right of their life, ours left of ours.
                    gap=(lambda x: (x-heart)/W) if side=="opponent" else (lambda x: (heart-x)/W)
                    icons=[i for i in icons if .04<=gap(i[0])<=.15]
                if len(icons)!=1:
                    return None
                x,y,w,h=icons[0]
                if kind=="life":
                    heart=x
                    if lit_green[y:y+h,x:x+w].sum()*2>w*h:
                        self.green_hud.add(1 if side=="opponent" else 0)
                left=(x+w)/W+.002
                box=(left,ny1,min(1,left+.045),ny2)
                try:
                    resources[f"{side}_{kind}"]=self.number(image,box)
                except RecognitionError:
                    # The digit reader misses a lit (blue) number and a lone
                    # "0"; plain text reads them, accepted only as 1-2 digits.
                    text=self.text(image,box,.5).strip() if hasattr(self.ocr,"text") else ""
                    if not re.fullmatch(r"\d{1,2}",text):
                        # A lone green-lit digit ("7") escapes both: read it
                        # again drawn white on a darkened HUD.
                        if whitened is None:
                            whitened=self._whiten_lit(frame)
                        try:
                            resources[f"{side}_{kind}"]=self.number(whitened,box)
                            continue
                        except RecognitionError:
                            return None
                    resources[f"{side}_{kind}"]=int(text)
        return resources

    # Our resource pair sits at fixed offsets left of our name text, which is
    # left-aligned in its box (measured on 1318-wide canvases; both the plain
    # layout and the layout shifted by a running-effect badge agree).
    NAME_TO_PILLZ=.1386
    NAME_TO_LIFE=.0596

    def _resource_shifts(self,image):
        if not hasattr(self.ocr,"tokens"):
            return []
        scale=getattr(self,"hud_scale",1.0)
        boxes={name:self.hud_box(box,ax,ay) for name,box,ax,ay in self.RESOURCE_BOXES}
        pillz=boxes["our_pillz"]
        strip=(.02,pillz[1],.98,pillz[3])
        shifts=[]
        for text,left,_ in self.ocr.tokens(image,strip,.9):
            if re.fullmatch(r"[+-]?\d{1,3}",text.strip()):
                continue
            shift=round(left-self.NAME_TO_PILLZ*scale-(pillz[0]+pillz[2])/2,4)
            if abs(shift)>.004 and ("our_",shift) not in shifts:
                shifts.append(("our_",shift))
        return shifts

    BADGE=re.compile(r"([+-]\s*\d+)\W*(POISON|TOXIN|CORROSION|COMBUST|MINDWIPE|HEAL|REGEN|DOPE|CONSUME)"
                     r"(?:\W*(MIN|MAX)\W*(\d+))?",re.I)

    def green_drains(self,running,hands,used):
        """The Dec 2026 client draws no badge for a running drain of life and
        pillz (e.g. Moriadanov's Mindwipe): the victim's heart, capsule and
        numbers turn green. For a green side with no known running effect,
        accept the drain only when exactly one played card could have put
        it there; otherwise leave it out rather than guess."""
        from .engine import PERSISTENT, Persistent, _card_effects
        green=getattr(self,"green_hud",set())
        if not green:
            return running
        state=SimpleNamespace(players=tuple(SimpleNamespace(hand=hand) for hand in hands))
        rows=[list(row) for row in running]
        for target in sorted(green):
            if rows[target]:
                continue
            found=set()
            for side in range(2):
                for index in used[side]:
                    try:
                        _,_,ability,bonus=_card_effects(state,side,index)
                    except ValueError:
                        continue
                    for e in ability+bonus:
                        if e.stat not in PERSISTENT or PERSISTENT[e.stat][0]!="both":
                            continue
                        targets=(0,1) if e.both else (1-side,) if e.opponent else (side,)
                        if target in targets:
                            _,slot,_=PERSISTENT[e.stat]
                            found.add(Persistent(e.stat,slot,e.amount,e.amount,e.minimum,e.maximum,side))
            if len(found)==1:
                rows[target].append(next(iter(found)))
        return tuple(tuple(row) for row in rows)

    def effect_badges(self,image,hands,used):
        """Running effects shown as badges, attributed to the card that caused them.

        Which HUD shows a badge does not say reliably whom it affects, and its
        Min/Max limit is often not drawn. A badge is accepted only when the
        played cards that could cause it all agree on the target and limits;
        otherwise it is ignored rather than guessed.
        """
        from .engine import PERSISTENT, Persistent, _card_effects
        if not hasattr(self.ocr,"tokens"):
            return ((),())
        badges=set()
        for y1,y2 in ((.90,1.0),(0,.1)):
            # Narrow crops keep small signs such as "+1" legible.
            for x1,x2 in ((.02,.52),(.48,.98),(.62,1.0),(.8,1.0)):
                text=" ".join(t for t,_,_ in self.ocr.tokens(image,(x1,y1,x2,y2),.5))
                for match in self.BADGE.finditer(text.replace("·"," ")):
                    badges.add((int(match[1].replace(" ","")),match[2].lower(),
                                (match[3].upper(),int(match[4])) if match[3] else None))
        if not badges:
            return ((),())
        causes=[]
        state=SimpleNamespace(players=tuple(SimpleNamespace(hand=hand) for hand in hands))
        for side in range(2):
            for index in used[side]:
                try:
                    _,_,ability,bonus=_card_effects(state,side,index)
                except ValueError:
                    continue
                causes+=[(side,e) for e in ability+bonus if e.stat in PERSISTENT]
        effects=({},{})
        for amount,kind,limit in sorted(badges,key=str):
            part,slot,_=PERSISTENT[kind]
            found=set()
            for side,e in causes:
                if e.stat!=kind or e.amount!=amount:
                    continue
                if limit and limit!=(("MIN",e.minimum) if amount<0 else ("MAX",e.maximum)):
                    continue
                running=Persistent(kind,slot,amount if part in {"life","both"} else 0,
                                   amount if part in {"pillz","both"} else 0,
                                   e.minimum,e.maximum,side)
                targets=(0,1) if e.both else (1-side,) if e.opponent else (side,)
                found.add(tuple((target,running) for target in targets))
            if len(found)==1:
                for target,running in next(iter(found)):
                    effects[target][slot]=running
        return tuple(tuple(row[k] for k in sorted(row)) for row in effects)

    def _agreeing_number(self,image,box):
        """Shifted reads must agree when nudged, so a clipped "12" can't read "1"."""
        step=.008*getattr(self,"hud_scale",1.0)
        values=[]
        for nudge in (0,-step,step):
            try:
                values.append(self.number(image,(box[0]+nudge,box[1],box[2]+nudge,box[3])))
            except RecognitionError:
                values.append(None)
        if values[0] is None or values.count(values[0])<2:
            raise RecognitionError(f"Resource or attack count is unreadable: {values!r}")
        return values[0]

    def _read_resources(self,image,shift):
        prefix,offset=shift if shift else ("",0)
        resources={}
        for name,box,ax,ay in self.RESOURCE_BOXES:
            target=self.hud_box(box,ax,ay)
            if prefix and name.startswith(prefix):
                if name=="our_life":
                    # Life keeps its own offset from the name, not pillz's.
                    pillz_box=self.hud_box(*[(b,ax2,ay2) for n,b,ax2,ay2 in self.RESOURCE_BOXES if n=="our_pillz"][0])
                    scale=getattr(self,"hud_scale",1.0)
                    name_left=(pillz_box[0]+pillz_box[2])/2+offset+self.NAME_TO_PILLZ*scale
                    centre=name_left-self.NAME_TO_LIFE*scale
                    half=(target[2]-target[0])/2
                    target=(centre-half,target[1],centre+half,target[3])
                else:
                    target=(target[0]+offset,target[1],target[2]+offset,target[3])
                if target[0]<0 or target[2]>1:
                    raise RecognitionError(f"{name}: shifted box leaves the canvas")
            try:
                if prefix and name.startswith(prefix):
                    resources[name]=self._agreeing_number(image,target)
                    continue
                resources[name]=self.number(image,target)
            except RecognitionError as error:
                if hasattr(self.ocr,"counter"):
                    try:
                        resources[name]=self.number(image,target,kind="counter")
                        continue
                    except RecognitionError:
                        pass
                raise RecognitionError(f"{name}: {error}") from error
        return resources

    def __init__(self,ocr=None,catalog=None):
        self.ocr=ocr or LocalOCR()
        self.catalog=catalog or Catalog()
        self.initial_hand=None

    def text(self,image,box,minimum=.85):
        return self.ocr.text(image,box,minimum)

    def stake_text(self,image):
        """Located stake-panel words for this frame (cached per image)."""
        cached=getattr(self,"_stake_cache",None)
        if cached and cached[0] is image:
            return cached[1]
        locate=getattr(self.ocr,"locate",None)
        found=locate(image,STAKE_SEARCH_BOX,.8) if locate else []
        self._stake_cache=(image,found)
        return found

    def stake_open(self,image):
        return any(_stake_label(text)=="confirm" for text,*_ in self.stake_text(image))

    def stake_targets(self,image,calibration=None):
        return stake_layout(self.stake_text(image),calibration)

    def banner(self,image):
        """The "ROUND n / 4 · YOUR TURN · mm:ss" strip (a layout hook: the
        older web client draws these pieces elsewhere; see vod.WorldReader)."""
        return self.text(image,(.27,.46,.73,.55),.8)

    def round_scene(self,image):
        """A phase hint only: board() must still verify the complete state."""
        banner=self.banner(image)
        self._last_banner=(id(image),banner)
        return bool(ROUND_SHOWN.search(banner)
                    and "yourturn" in normalize(banner))

    def title(self,image,box,minimum=.8):
        return self.ocr.title(image,box,minimum) if hasattr(self.ocr,"title") else self.text(image,box,minimum)

    def precise_text(self,image,box,minimum=.85):
        return self.ocr.precise_text(image,box,minimum) if hasattr(self.ocr,"precise_text") else self.text(image,box,minimum)

    def card_name(self,image,x,y,side,minimum=.8):
        if side==1:
            raised=self.raised_title(image,x,minimum)
            if raised:
                return raised
        return self.title(image,(x-.055,y-.02,x+.065,y+.08),minimum)

    def raised_names(self,image,hand,used):
        """Which of the opponent's cards (not in `used`) stand raised, by the
        title above the others'. One wide look missed Tortuga's and Ursula's
        (live, 23 Dec 2026), so each column is read as well."""
        wide=normalize(self.text(image,(.1,.065,.97,.125),.5))
        found=set()
        for i,x in enumerate(self.CENTERS):
            if i in used:
                continue
            name=normalize(hand[i].name)
            if name in wide or name in normalize(self.precise_text(image,(x-.07,.075,x+.085,.115),.5)):
                found.add(i)
        return found

    def clash_cards(self,image,hands,used):
        """(ours, theirs): the two cards on the clash screen, theirs large at
        the left and ours at the right. None unless both titles name a card
        still to be played (then it is no other screen)."""
        found=[]
        for side,box in ((1,(.135,.17,.305,.23)),(0,(.75,.335,.91,.395))):
            title=normalize(self.text(image,box,.6))
            named=[i for i,c in enumerate(hands[side]) if i not in used[side] and title
                   and difflib.SequenceMatcher(None,normalize(c.name),title).ratio()>=.8]
            if len(named)!=1:
                return None
            found.append(named[0])
        return found[1],found[0]

    def raised_title(self,image,x,minimum=.8):
        if not self.raised_marker(image,x):
            return ""
        # Some enlarged cards rise higher than the usual title band.
        for top in (.075,.06):
            raised=self.precise_text(image,(x-.025,top,x+.085,.115),minimum)
            if len(re.sub(r"[^a-z]","",normalize(raised)))>=3:
                return raised
        return ""

    @staticmethod
    def raised_marker(image,x):
        """Find the white/silver selection disc, not letters in scenery above a card."""
        import cv2
        import numpy as np
        w,h=image.size
        left,top=int((x-.08)*w),int(.045*h)
        pixels=np.array(image.convert("RGB"))[top:int(.115*h),left:int((x-.04)*w)]
        white=((pixels.min(axis=2)>195)*255).astype("uint8")
        contours,_=cv2.findContours(white,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area=cv2.contourArea(contour)
            perimeter=cv2.arcLength(contour,True)
            bx,by,bw,bh=cv2.boundingRect(contour)
            if (70<=area<=650 and .65<=bw/bh<=1.5 and perimeter
                    and 4*3.14159*area/(perimeter*perimeter)>.60
                    and top+by+bh/2 < .11*h):
                return True
        mx=pixels.max(axis=2).astype("int16")
        mn=pixels.min(axis=2).astype("int16")
        pill=(((mn>155)&((mx-mn)<35))*255).astype("uint8")
        pill=cv2.morphologyEx(pill,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        contours,_=cv2.findContours(pill,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            hull=cv2.convexHull(contour)
            area=cv2.contourArea(contour)
            hull_area=cv2.contourArea(hull)
            hull_per=cv2.arcLength(hull,True)
            bx,by,bw,bh=cv2.boundingRect(contour)
            if (140<=area<=900 and .65<=bw/bh<=1.5 and hull_per
                    and 4*3.14159*hull_area/(hull_per*hull_per)>.65
                    and top+by+bh/2 < .11*h):
                return True
        return False

    @staticmethod
    def played_marker(image,x,side):
        import numpy as np
        w,h=image.size
        y=.695 if side==0 else .245
        p=np.array(image.convert("RGB"))[int((y+.006)*h):int((y+.045)*h),int((x-.025)*w):int((x+.005)*w)]
        r,g,b=[p[:,:,i].astype("int16") for i in range(3)]
        purple=(r>80)&(b>100)&(g<r*.7)&(g<b*.7)
        yellow=(r>170)&(g>140)&(b<120)
        star_y=.785 if side==0 else .335
        # Our selected card is drawn enlarged, which moves its lit stars below
        # the resting bar. Purple/yellow art must not make it look played.
        star_bottom=star_y+(.03 if side==0 else .012)
        stars=np.array(image.convert("RGB"))[int((star_y-.012)*h):int(star_bottom*h),int((x-.05)*w):int((x+.05)*w)].astype("int16")
        sr,sg,sb=[stars[:,:,i] for i in range(3)]
        bright_stars=(sr>200)&(sg>120)&(sb<sg*.55)
        # A played card is darkened all over. Foil and purple art can look like
        # the pill marker, but its ability text stays bright until it is played.
        text_y=.82 if side==0 else .37
        panel=np.array(image.convert("RGB"))[int(text_y*h):int((text_y+.07)*h),int((x-.025)*w):int((x+.06)*w)]
        lit_text=panel.size and (panel.min(axis=2)>200).mean()>.01
        return bool(purple.sum()>=6 and yellow.sum()>=4 and bright_stars.sum()<3 and not lit_text)

    # The Dec 2026 browser client draws a played card in greyscale with no
    # pill marker; only the live Advisor reader looks for that.
    GREY_PLAYED=False
    _doubts=0

    @staticmethod
    def grey_card(image,x,side):
        """Played, in the Dec 2026 client: the card's stars and stat pills go
        grey (its art can stay in colour for a while). A card in hand always
        has at least one lit star, yellow or (on some cards) blue, and blue
        stat icons: 50+ such pixels on 1318-wide frames, with few exceptions."""
        import numpy as np
        w,h=image.size
        star_y=.785 if side==0 else .335
        p=np.asarray(image.convert("RGB"))[int((star_y-.02)*h):int((star_y+.03)*h),int((x-.06)*w):int((x+.06)*w)].astype("int16")
        if not p.size:
            return False
        r,g,b=p[...,0],p[...,1],p[...,2]
        lit=(((r>200)&(g>120)&(b<g*.55))|((b>190)&(b-r>45)&(g>140))).sum()*(1318/w)**2
        # Clan symbols in the ability text stay blue on a played card (Slatter,
        # live 13 Dec 2026: 32): below 50 the stat icons decide.
        if lit>=50:
            return False
        # Some cards have dark stars even in hand (Eyrton Cr, live 12 Dec
        # 2026). In hand the power icon is blue and the damage icon red;
        # played, both are black, and art left in colour shows at most one of
        # the two (blue up to 111 px when red shows too; Eyrton Cr has 260,
        # Dark Nunavik on his red frame 155, with 42 lit star pixels).
        import cv2
        top,bottom=(.70,.91) if side==0 else (.27,.46)
        icons=np.asarray(image.convert("RGB"))[int(top*h):int(bottom*h),int((x-.075)*w):int((x-.035)*w)]
        hue,sat,val=(channel.astype("int16") for channel in cv2.split(cv2.cvtColor(icons,cv2.COLOR_RGB2HSV)))
        blue=((hue>100)&(hue<125)&(sat>90)&(val>90)).sum()*(1318/w)**2
        red=(((hue<6)|(hue>168))&(sat>150)&(val>100)).sum()*(1318/w)**2
        if blue>=133 and red>=60:
            return False
        # Beside a raised card the others shrink to 80%, and so does the blue
        # icon (Dark Kerozinn, live 25 Dec 2026: 59 to 76, with 36 to 41 lit
        # pixels of his white stars; no advice for a whole round). A played
        # card has its bar; the cards of a fight light up no stars there.
        if lit>=25 and blue>=50 and red>=60 and CanvasReader.printed_lead(None,image,x,side) is None:
            return False
        # Ld frames: white stars, violet and pink icons (Gregor Ld, live 23
        # Dec 2026: a card in hand taken for played). Read inside the frame,
        # away from the scenery; a played card there has its bar.
        icons=icons[:,int(.013*w):int(.035*w)]
        hue,sat,val=(channel.astype("int16") for channel in cv2.split(cv2.cvtColor(icons,cv2.COLOR_RGB2HSV)))
        violet=((hue>=100)&(hue<=145)&(sat>90)&(val>90)).sum()*(1318/w)**2
        pink=(((hue<6)|(hue>=150))&(sat>120)&(val>100)).sum()*(1318/w)**2
        return not (violet>=133 and pink>=60 and CanvasReader.printed_lead(None,image,x,side) is None)

    def _at_full_size(self,image):
        full=getattr(self,"capture",None)
        if (full is not None and full.width>image.width
                and abs(full.width/full.height-image.width/image.height)<.02):
            return full
        return image

    def _bet_window(self,image,x,side):
        """The pixels around a played card's bet, as bet_label takes them."""
        import numpy as np
        from PIL import Image
        image=self._at_full_size(image)
        w,h=image.size
        y=.695 if side==0 else .245
        part=image.crop((round((x-46/1318)*w),round((y-15/744)*h),round((x+50/1318)*w),round((y+40/744)*h)))
        return np.array(part.convert("RGB").resize((96,55),Image.LANCZOS))

    def leaning_bet(self,image,x,side):
        """The likeliest bet on a label printed_bet() leaves unread, for board()
        to hold against the life and pillz; None without one."""
        from .bet_label import leaning
        count=leaning(self._bet_window(image,x,side))
        return None if count is None else count-1

    def printed_bet(self,image,x,side):
        """The bet on a greyed card's label, "x6 / ROUND 1" (six with the free
        pill), which the game shows since 13 Dec 2026. None when unsure."""
        from PIL import Image
        # Compared with pictures of the digits first: text OCR misses most
        # labels at 1318 wide (23 Dec 2026).
        from .bet_label import read as read_label
        count=read_label(self._bet_window(image,x,side))
        image=self._at_full_size(image)
        w,h=image.size
        y=.695 if side==0 else .245
        if count is not None:
            return count-1
        crop=image.crop((int((x-.034)*w),int((y-.02)*h),int((x+.036)*w),int((y+.05)*h)))
        scale=max(1,round(240/crop.width))
        label=re.compile(r"[x×]\s*(\d{1,2})\s*roun",re.I)
        def read(times,minimum):
            return label.search(self.ocr.text(crop.resize((crop.width*times,crop.height*times),Image.LANCZOS),(0,0,1,1),minimum))
        match=read(scale,.75)
        if match is None:
            # Read faintly: the digit reader or another size has to agree.
            match=read(scale,.4)
            if match is None:
                return None
            digit=image.crop((int((x+.001)*w),int((y-.002)*h),int((x+.018)*w),int((y+.026)*h)))
            if self.ocr.number(digit,(0,0,1,1)).strip()!=match[1]:
                again=read(scale+1,.4)
                if again is None or again[1]!=match[1]:
                    return None
        count=int(match[1])
        return count-1 if 1<=count<=40 else None

    def printed_lead(self,image,x,side):
        """Whether a greyed card was played first in its round: the bar under
        its bet is yellow, or blue when it answered. None without a bar."""
        import numpy as np
        w,h=image.size
        y=.695 if side==0 else .245
        p=np.asarray(image.convert("RGB"))[int((y+.035)*h):int((y+.075)*h),int((x-.03)*w):int((x+.035)*w)].astype("int16")
        r,g,b=p[...,0],p[...,1],p[...,2]
        yellow=((r>190)&(g>130)&(b<110)).sum(axis=1).max(initial=0)
        blue=((b>190)&(r<140)&(g>110)).sum(axis=1).max(initial=0)
        long=.3*p.shape[1]
        if max(yellow,blue)<long or min(yellow,blue)>=long:
            return None
        return bool(yellow>blue)

    def played_pillz(self,image,x,side):
        """Read only verified dimmed-card markers, including the free pill.
        A greyed card (GREY_PLAYED) is played: its bid is read off its label,
        or, where that can't be read, UNREAD_SPEND and worked out from the
        life/pillz change in board()."""
        if self.GREY_PLAYED and self.grey_card(image,x,side):
            bid=self.printed_bet(image,x,side)
            return UNREAD_SPEND if bid is None else bid
        if self.GREY_PLAYED and self.printed_lead(image,x,side) is not None:
            # Played, though its stars looked lit: the gold statue behind the
            # leftmost card (live, 16 Dec 2026: Krudo&Kravian, round 3 without
            # advice) or the yellow ROUND banner sweeping over it. Its label's
            # bar and bet both show; on all saved frames the two together came
            # only from played cards.
            bid=self.printed_bet(image,x,side)
            if bid is not None:
                return bid
            from .bet_label import capsule
            if self.played_marker(image,x,side) and capsule(self._bet_window(image,x,side)) is not None:
                # Bar and capsule show, only the number is not read (Omicron,
                # live 23 Dec 2026, among coloured scenery). The two together
                # were on none of 1,326 cards in hand; a shimmer over Aviria
                # Ld's foil had the capsule's colours, not its shape.
                return UNREAD_SPEND
        if not self.played_marker(image,x,side):
            return None
        y=.695 if side==0 else .245
        count=None
        if hasattr(self,"ocr") and hasattr(self.ocr,"text"):
            raw=self.text(image,(x-.005,y,x+.05,y+.06),.75)
            match=re.search(r"[x×]\s*(\d{1,2})\b",raw,re.I)
            if match:
                count=int(match[1])
        if count is None:
            try:
                count=self.number(image,(x+.007,y+.003,x+.04,y+.052),kind="counter")
            except RecognitionError:
                if self.GREY_PLAYED:
                    # In colour, with neither bet nor bar: a card in hand whose
                    # purple and yellow art passed for a marker (live, 23 Dec
                    # 2026: Dark Eloxia and Kusm cost two rounds their advice).
                    # The count of played cards must still match the round.
                    return None
                raise
        if not 1<=count<=99:
            raise RecognitionError("Played pill multiplier is outside the supported range")
        return count-1

    # The usual box cuts the top off an opponent's damage digit: 18 of 56 went
    # unread on first boards (live, 23 Dec 2026), none with it 4 pixels higher.
    DAMAGE_RISE=-.0055

    @staticmethod
    def stat_box(x,y,damage=False):
        return (x-.075,y+(.035 if damage else -.045),x-.025,y+(.09 if damage else .03))

    def number(self,image,box,kind="number"):
        if kind in ("attack","damage"):
            text=self.ocr.number(image,box,palette=kind)
        elif kind=="counter" and hasattr(self.ocr,"counter"):
            text=self.ocr.counter(image,box)
        else:
            text=self.ocr.number(image,box) if hasattr(self.ocr,"number") else self.text(image,box)
        if not re.fullmatch(r"\s*\d{1,3}\s*",text):
            raise RecognitionError(f"Resource or attack count is unreadable: {text!r}")
        return int(text)

    def panel_number(self,image,box,kind):
        return self.number(image,box,kind)

    @staticmethod
    def _star_mask(strip):
        r,g,b=(strip[:,:,i].astype("int16") for i in range(3))
        gold=(r>170)&(g>120)&(b<100)
        # Limited (Ld) and similar cards draw their stars pale blue.
        blue=(b>170)&(g>150)&(b>r+25)
        return gold|blue

    @staticmethod
    def _star_runs(mask,minimum=3,maximum=14):
        occupied=(mask.sum(axis=0)>=3).tolist()
        runs=[]
        current=0
        for value in occupied+[False]:
            if value:
                current+=1
            elif current:
                if minimum<=current<=maximum:
                    runs.append(current)
                current=0
        return runs

    @staticmethod
    def _shiny_star_mask(strip):
        """Shiny cards: white stars with only a rim of pale blue."""
        r,g,b=(strip[:,:,i].astype("int16") for i in range(3))
        return CanvasReader._star_mask(strip)|((strip.min(axis=2)>170)&(b>=r-10))

    def _played_level(self,image,x,side,stat_y,text):
        """A played card seen for the first time: the level whose power and
        damage it prints, else None. By name alone it is taken at its top
        level: Scylla Cr 6/3 as 7/5 after joining in round 2 (live, 23 Dec 2026)."""
        known=self.catalog.star_catalog.resolve(text)
        if known is None:
            return None
        def readings(is_damage):
            found=set()
            for drop in (0,self.DAMAGE_RISE) if side==1 and is_damage else (0,):
                try:
                    found.add(self.number(image,self.stat_box(x,stat_y+drop,is_damage)))
                except RecognitionError:
                    pass
            return found
        powers,damages=readings(False),readings(True)
        fits=[e for e in self.catalog.star_catalog.levels(known) if e.power in powers and e.damage in damages]
        return fits[0].card if len(fits)==1 else None

    def stars(self,image,x,y):
        """The lit stars of a card. The rims alone undercount a shiny card
        (Kusm 2 stars as 1, live 23 Dec 2026), white alone runs into the glare
        of others: the white count is taken only where it finds more."""
        count=self._count_stars(image,x,y,self._star_mask)
        try:
            return max(count,self._count_stars(image,x,y,self._shiny_star_mask))
        except RecognitionError:
            return count

    def _count_stars(self,image,x,y,star_mask):
        """Count lit stars as star-sized blobs sitting inside the dark star bar.

        Bright card art beside the bar is too tall or not framed by the bar, so
        it is not counted. Gold and pale-blue (Ld) stars both count; grey
        unearned stars do not. Inconsistent evidence raises instead of guessing.
        """
        import cv2
        import numpy as np
        pixels=np.array(image.convert("RGB"))
        h,w,_=pixels.shape
        unit=h/744
        x1,x2=max(0,int((x-.05)*w)),min(w,int((x+.05)*w))
        y1,y2=max(0,int((y-.02)*h)),min(h,int((y+.02)*h))
        window=pixels[y1:y2,x1:x2]
        mask=star_mask(window).astype("uint8")
        r,g,b=(window[:,:,i].astype("int16") for i in range(3))
        # The bar is near-black, or green while a highlighted condition applies.
        dark=(window.max(axis=2)<95)|((r<90)&(g>r+30)&(g>b+10)&(g<200))
        count,_,stats,centroids=cv2.connectedComponentsWithStats(mask,connectivity=8)
        stars=[]
        for i in range(1,count):
            bx,by,bw,bh,area=stats[i]
            if not (4*unit<=bw<=16*unit and 4*unit<=bh<=14*unit and area>=10*unit*unit):
                continue
            gap=max(2,int(round(2*unit)))
            above,below=by-gap,by+bh-1+gap
            if above<0 or below>=dark.shape[0]:
                continue
            columns=slice(bx,bx+bw)
            if dark[above,columns].mean()<.5 or dark[below,columns].mean()<.5:
                continue
            stars.append((centroids[i],bh))
        # Stars of one card are drawn alike; drop shorter bright scraps of art.
        tallest=max((height for _,height in stars),default=0)
        stars=[centre for centre,height in stars if height>=.7*tallest]
        if not stars:
            raise RecognitionError("Evolution stars could not be counted")
        # All stars of one card share a baseline; keep the largest aligned row.
        rows=[[c for c in stars if abs(c[1]-ref[1])<=3*unit] for ref in stars]
        row=max(rows,key=len)
        if not 1<=len(row)<=5 or len(row)!=len(stars):
            raise RecognitionError("Evolution stars could not be counted")
        return len(row)

    def day(self,image):
        """False for the blue night moon, True for the yellow day icon, else None."""
        if self.GREY_PLAYED and hasattr(image,"convert"):
            zoom=self._hud_zoom(image)
            if zoom!=1:
                kept,self.hud_scale=getattr(self,"hud_scale",1.0),1.0
                try:
                    return self._day(self._hud_at_reading_size(image,zoom))
                finally:
                    self.hud_scale=kept
        return self._day(image)

    def _day(self,image):
        if self._night_moon(image):
            return False
        import numpy as np
        w,h=image.size
        x1,y1,x2,y2=self.hud_box((.79,0,.825,.08),"right","top")
        p=np.array(image.crop((int(w*x1),int(h*y1),int(w*x2),int(h*y2))).convert("RGB"))
        yellow=(p[:,:,0]>180)&(p[:,:,1]>140)&(p[:,:,2]<90)
        return True if yellow.sum()>20 else None

    def _night_moon(self,image):
        """Find the crescent on its dark HUD panel, wherever a badge pushed it.

        Blue scenery is rejected by requiring the icon's size, thin shape and
        dark surroundings.
        """
        import cv2
        import numpy as np
        w,h=image.size
        x1,y1,x2,y2=self.hud_box((.58,0,.85,.094),"right","top")
        p=np.array(image.crop((max(0,int(w*x1)),int(h*y1),int(w*x2),int(h*y2))).convert("RGB")).astype("int16")
        r,g,b=(p[:,:,i] for i in range(3))
        blue=((b>180)&(g>110)&(r<130)&(b-r>90)).astype("uint8")
        unit=getattr(self,"hud_scale",1.0)*h/744
        count,_,stats,_=cv2.connectedComponentsWithStats(blue,connectivity=8)
        for i in range(1,count):
            x,y,cw,ch,area=stats[i]
            if not (15*unit<=cw<=23*unit and 18*unit<=ch<=26*unit
                    and 80*unit*unit<=area<=215*unit*unit):
                # 185 on a live frame at 1319 wide, but 170 to 180 on its saved
                # JPEG: with a limit of 180 the clock was unread in 88 of 140
                # live rounds of 23 and 24 Dec 2026, and in no replay.
                continue
            pad=max(2,int(round(5*unit)))
            around=p[max(0,y-pad):y+ch+pad,max(0,x-pad):x+cw+pad]
            if (around.max(axis=2)<110).mean()>.6:
                return True
        return False

    def diagnostics(self,image):
        """Read every crop independently. Never click, require a timer, or stop at
        the first unknown name. Useful on a saved board long after a match ends.
        """
        banner=self.text(image,(.27,.46,.73,.55),.7)
        report={"phase":"round_board","banner":banner,"day":None,"cards":[]}
        if not re.search(r"ROUND\s*[1-4]\s*[/|]\s*4",banner,re.I):
            screen=self.text(image,(0,0,1,1),.7)
            text=normalize(screen)
            report["phase"]=("stake_panel" if "confirmthestake" in text else
                             "match_result" if "playagain" in text and ("victory" in text or "defeat" in text) else
                             "training_menu" if "training" in text and "play" in text else "not_round_board")
            report["screen_text"]=screen
            return report
        report["day"]=self.day(image)
        report["round"]=int(re.search(r"ROUND\s*([1-4])",banner,re.I)[1])
        seconds=self.turn_seconds(image)
        report["seconds_left"]=seconds
        report["our_turn"]="yourturn" in normalize(banner)
        report["resources"]={}
        for label,reference,ax,ay in self.RESOURCE_BOXES:
            box=self.hud_box(reference,ax,ay)
            try:
                report["resources"][label]=self.number(image,box)
            except RecognitionError as error:
                report["resources"][label+"_error"]=str(error)
        raised=[]
        for side,(name_y,stat_y,star_y) in enumerate(((.54,.80,.785),(.09,.35,.335))):
            for i,x in enumerate(self.CENTERS):
                title=self.raised_title(image,x) if side==1 else ""
                name=title or self.title(image,(x-.055,name_y-.02,x+.065,name_y+.08),.8)
                marker=self.played_marker(image,x,side)
                entry={"side":side,"slot":i,"name":name,"used":marker}
                if marker:
                    try:
                        entry["paid_pillz"]=self.played_pillz(image,x,side)
                    except RecognitionError as error:
                        entry["paid_pillz_error"]=str(error)
                elif title:
                    raised.append(i)
                operations=(
                    ("power",lambda:self.number(image,self.stat_box(x,stat_y))),
                    ("damage",lambda:self.number(image,self.stat_box(x,stat_y,True))),
                    ("stars",lambda:self.stars(image,x,star_y)))
                if entry["used"]:
                    entry["stats_status"]="played card; retain previously verified base stats"
                    operations=()
                for label,operation in operations+(("catalog",lambda:self.catalog.identify(entry["name"],report["day"],None if entry["used"] else tuple(entry.get(k) for k in ("power","damage","stars"))).name),):
                    try:
                        entry[label]=operation()
                    except ValueError as error:
                        entry[label+"_error"]=str(error)
                report["cards"].append(entry)
        report["observed_card"]=raised[0] if len(raised)==1 else None
        if len(raised)>1:
            report["lead_error"]="Multiple raised opponent titles"
        report["recognition_complete"]=all(
            c["name"] and not any(key.endswith("_error") and key!="catalog_error" for key in c)
            for c in report["cards"]) and not any(key.endswith("_error") for key in report["resources"]) and len(raised)<=1
        if any(sum(c["used"] for c in report["cards"] if c["side"]==side)!=report["round"]-1 for side in range(2)):
            report["played_count_error"]="Played-card markers disagree with the round number"
            report["recognition_complete"]=False
        report["recognition_complete"] = report["recognition_complete"] and report["seconds_left"] is not None
        report["engine_ready"]=report["recognition_complete"] and all("catalog_error" not in c for c in report["cards"])
        return report

    def card_text(self,image,x,side,drop=0):
        top=(.815 if side==0 else .365)+drop
        return self.text(image,(x-.035,top,x+.08,top+.105),.5)

    def card_by_face(self,image,x,side,power,damage,stars):
        """The catalog card with these printed numbers and this ability and
        bonus text, or None. A raised lead's text sits a little lower, and
        higher on the smaller cards beside it."""
        for drop in (0,self.SELECTED_DROP,-self.SELECTED_DROP,-.03,-.04):
            evo=self.catalog.star_catalog.by_face(self.card_text(image,x,side,drop),power,damage,stars)
            if evo is not None:
                return evo
        return None

    def _known_card(self,image,x,side,text,card):
        """`card` was never identified: name it from this frame's title or
        text if they agree with its numbers, else keep it as it is."""
        evo=self.catalog.star_catalog.resolve(text,stars=card.stars,power=card.power,damage=card.damage)
        if evo is None or (evo.power,evo.damage)!=(card.power,card.damage):
            evo=self.card_by_face(image,x,side,card.power,card.damage,card.stars)
        return evo.card if evo is not None else card

    def opponent_lead(self,image,hands,used,raised_titles):
        """Opponent card indices drawn as a revealed lead (a layout hook)."""
        lifted=[]
        for i,x in enumerate(self.CENTERS):
            if i in used[1]:
                continue
            # A revealed opponent lead is enlarged upward. Require its name to
            # appear in the narrow raised title band, not just a bright card.
            title=raised_titles.get(i,"")
            if normalize(title)==normalize(hands[1][i].name):
                lifted.append(i)
        if not lifted:
            # Legendary (Ld) frames have no white selection disc. Read a wider
            # raised-title band and accept only the card's own name there.
            import difflib
            from .star_catalog import _LOOKALIKE
            # "ED-O" reads as "ED-0" (live, 23 Dec 2026).
            plain=lambda text: normalize(text).translate(_LOOKALIKE)
            for i,x in enumerate(self.CENTERS):
                if i in used[1]:
                    continue
                name=plain(hands[1][i].name)
                # Over the first card the band also holds the end of a long guild
                # name ("teurs CORVINE", live 21 Dec 2026): then without it.
                for reach in (.07,.04) if i==0 else (.07,):
                    words=self.precise_text(image,(x-reach,.075,x+.085,.115),.7).split()
                    # Or the club name runs over the title's first letter
                    # ("TECR RUTUS", live 23 Dec 2026): then what follows it.
                    bands=[plain(" ".join(words[k:])) for k in range(len(words) if i==0 else 1)]
                    # A short name must match whole ("TOR", live 13 Dec 2026).
                    if any((len(band)>=3 and band==name) or (len(band)>=4 and difflib.SequenceMatcher(None,band,name).ratio()>=.8)
                           for band in bands):
                        lifted.append(i)
                        break
        if not lifted and self.GREY_PLAYED and 0 not in used[1] and len(hands[1])==4:
            # A long player name covers the raised first card's title (live,
            # 27 Dec 2026: a minute of round 3 without advice). Their other
            # three shrink only for a lead, so if all three stand lower it is
            # the first.
            if all(self._title_reads(image,hands,i,.140,.172) for i in (1,2,3)):
                return [0]
        if len(lifted)==1 and self.GREY_PLAYED and self._only_hovered(image,hands,lifted[0]):
            return []
        return lifted

    def _title_reads(self,image,hands,i,top,bottom):
        """Their card i's own name stands between these heights."""
        import difflib
        x=self.CENTERS[i]
        return difflib.SequenceMatcher(None,normalize(self.precise_text(image,(x-.055,top,x+.065,bottom),.7)),
                                       normalize(hands[1][i].name)).ratio()>=.6

    def _only_hovered(self,image,hands,lead):
        """The mouse over an opponent's card lifts it a little, like a small
        lead: at 16:29 on 23 Dec 2026 round 1 was advised as an answer to
        Excess Ld though the first move was ours. A real lead also shrinks
        their other cards, whose titles then stand lower. In 321 live boards
        of that day the titles never stood at both heights."""
        reads=lambda i,top,bottom: self._title_reads(image,hands,i,top,bottom)
        for i in range(len(hands[1])):
            if i==lead:
                continue
            if reads(i,.140,.172):
                return False
            if reads(i,.107,.140):
                return True
        return False

    def _read_ahead(self,image):
        """Read every card's power and damage at once. Reading them one after
        another was most of the 3-6 s before a match's first suggestion (23
        Dec 2026). The answers are only remembered by the OCR: board() asks
        for each again where it needs it, and decides as before."""
        if not isinstance(self.ocr,LocalOCR):
            return
        from concurrent.futures import ThreadPoolExecutor
        def read(box):
            try:
                self.ocr.number(image,box,fallback=False)
            except Exception:
                pass            # board() meets the same trouble, and reports it
        boxes=[self.stat_box(x,row[2]+(self.DAMAGE_RISE if side and damage else 0),damage)
               for side,row in enumerate(self.CARD_ROWS) for x in self.CENTERS for damage in (False,True)]
        with ThreadPoolExecutor(getattr(self.ocr,"side_by_side",6)) as pool:
            list(pool.map(read,boxes))

    def board(self,image,previous=None,submitted=None,allow_mid_match=False):
        cached_banner=getattr(self,"_last_banner",None)
        if cached_banner is not None and cached_banner[0]==id(image):
            banner=cached_banner[1]
            self._last_banner=None
        else:
            banner=self.banner(image)
        if "yourturn" not in normalize(banner):
            # They lead round 4: "OPPONENT'S TURN" stands over the full board,
            # and once they choose our stake panel opens at once (one card
            # left), so no YOUR TURN board follows (live, 21 Dec 2026). When
            # the lead is ours, the banner follows our own bet: no board.
            shown=ROUND_SHOWN.search(banner)
            if not (opponents_turn(banner) and shown and shown[1]=="4" and allow_mid_match
                    and previous is not None and previous.round==3
                    and not getattr(self,"_opponent_to_lead",False)):
                return None
            self._last_banner=(id(image),"ROUND 4/4 YOUR TURN")
            self._opponent_to_lead=True
            try:
                return CanvasReader.board(self,image,previous,submitted,allow_mid_match)
            except RecognitionError as error:
                if "we hold the initiative" in str(error):
                    self.round_now=None         # not a board of ours to read
                    return None
                raise
            finally:
                self._opponent_to_lead=False
        match=ROUND_SHOWN.search(banner)
        if not match and allow_mid_match:
            # Recordings: a card edge clips the word ("RO4/4 YOURTURN 01:00").
            match=re.search(r"\bR[A-Z]{0,4}\s*(\d)\s*[/|]\s*4",banner,re.I)
        seconds=self.turn_seconds(image)
        # The Advisor (mid-match reading) never clicks, so a short clock is no
        # reason to end its session.
        if seconds is not None and seconds<12 and not allow_mid_match:
            raise RecognitionError("Fewer than 12 seconds remain; stopping before a rushed input")
        # Reading a recording, a flipping card often hides "ROUND n/4" while
        # "YOUR TURN" and the clock stay readable (the last board can show
        # nothing else, part 68): the played-card overlays then give the
        # round, which must be the one after the accepted board.
        hidden_round=(not match and seconds is not None and allow_mid_match
                      and previous is not None and previous.round<4)
        if (not match and not hidden_round) or seconds is None:
            # A raised/flipping card can occlude the round banner. This frame
            # authorizes no action; wait for a complete board instead of ending
            # the session on a short animation. Known short clocks still stop.
            return None
        round_no=int(match[1]) if match else previous.round+1
        if match:       # as printed, not guessed: of this YOUR TURN board, readable or not
            self.round_seen=self.round_now=round_no
        if previous is None and round_no!=1 and not allow_mid_match:
            raise RecognitionError("Start recognition at round 1 before any card is played")
        if allow_mid_match and previous is not None and round_no<previous.round:
            self.initial_hand=None
            previous=None
        day=self.day(image)
        hands=[]
        spent=[]
        doubted=[]      # cards taken at a level that prints other numbers than were read
        raised_titles={}
        if self.GREY_PLAYED and self.initial_hand is None:
            self._read_ahead(image)
        for side, (name_y,overlay_y,stat_y,star_y) in enumerate(self.CARD_ROWS):
            hand=[]
            used=[]
            for i,x in enumerate(self.CENTERS):
                if side==1:
                    rt=self.raised_title(image,x,.8)
                    raised_titles[i]=rt
                    text=rt or self.title(image,(x-.055,name_y-.02,x+.065,name_y+.08),.8)
                    if (self.GREY_PLAYED and i==0 and self.initial_hand is None
                            and self.catalog.star_catalog is not None):
                        # The end of their club name stands just above this
                        # card's title: "ger" of "Hunger" over Dobbs Ld, "TE CR"
                        # over Zhu Tang (live, 23 Dec 2026). Start below it.
                        # Where the usual read names no card, a lower score will
                        # do for a name that is one (Dobbs Ld a frame later).
                        names=lambda t: bool(t.strip()) and self.catalog.star_catalog.resolve(t) is not None
                        for top,score in ((.005,.8),) if names(text) else ((.005,.8),(.01,.8),(.005,.6),(.01,.6)):
                            below=self.title(image,(x-.055,name_y+top,x+.065,name_y+.08),score)
                            if names(below):
                                text=below
                                break
                else:
                    text=self.card_name(image,x,name_y,side,.8)
                played=self.played_pillz(image,x,side)
                used.append(played)
                cached=None
                # A running-effect badge pushes the Forfeit button down over
                # all or part of the opponent's last title.
                covered=side==1 and "forfe" in normalize(text)
                if self.initial_hand is not None:
                    prev_card=self.initial_hand[side][i]
                    if (self.GREY_PLAYED and prev_card.clan=="Unknown" and played is None
                            and self.catalog.star_catalog is not None):
                        # Never identified: this frame may show it better.
                        cached=self._known_card(image,x,side,text,prev_card)
                    elif covered or normalize(text)==normalize(prev_card.name):
                        cached=prev_card
                    elif self.catalog.star_catalog is not None and played is not None:
                        # Dimmed played cards have low-contrast titles; retain Round 1 identity.
                        cached=prev_card
                    elif self.catalog.star_catalog is not None and text.strip():
                        resolved=self.catalog.star_catalog.resolve(text)
                        # A title that names no card at all (garbled while
                        # animating, or covered by the Forfeit button) cannot
                        # change a hand that is fixed for the whole match.
                        if resolved is None or resolved.norm_name==normalize(prev_card.name):
                            cached=prev_card
                if cached is not None:
                    c=cached
                elif covered and played is None:
                    # Wait rather than invent a card that can still be played.
                    return None
                elif covered:
                    c=Card(name=f"Played-{side}-{i+1}",power=1,damage=1,stars=1,clan="Unknown")
                elif self.initial_hand is not None and not text.strip():
                    if allow_mid_match and previous is not None:
                        # Recordings: the dealt card-back flies over a title
                        # while the last board is up (part 68); the hand is
                        # fixed, and the overlays and the engine still check
                        # the transition.
                        c=self.initial_hand[side][i]
                    else:
                        # Card is mid-animation/flipping; wait for a clean board frame.
                        return None
                elif self.initial_hand is not None and not allow_mid_match:
                    raise RecognitionError("Hand/order changed; start a fresh session for each match")
                elif allow_mid_match and played is not None:
                    try:
                        c=self.catalog.identify(text,day,None)
                        if self.GREY_PLAYED and self.catalog.star_catalog is not None:
                            c=self._played_level(image,x,side,stat_y,text) or c
                    except RecognitionError:
                        c=Card(name=text.strip() or f"Played-{side}-{i+1}",power=1,damage=1,stars=1,clan="Unknown")
                else:
                    if self.catalog.star_catalog is not None:
                        # Printed power/damage pick the level; stars only break
                        # ties. Either may be unreadable, but not both.
                        # Our selected card is drawn enlarged, so its stars and
                        # stats sit lower than on a resting card.
                        # A raised opposing lead moves its stars and stats too:
                        # up in most windows, down where it is also drawn
                        # enlarged (part 55), so try both.
                        offsets=(0,self.SELECTED_DROP) if side==0 else (0,-self.SELECTED_DROP,self.SELECTED_DROP)
                        star_offsets=offsets
                        def optional(read,offsets=offsets):
                            for drop in offsets:
                                try:
                                    return read(drop)
                                except RecognitionError:
                                    pass
                            return None
                        stars=optional(lambda d:self.stars(image,x,star_y+d),star_offsets)
                        power=optional(lambda d:self.number(image,self.stat_box(x,stat_y+d)))
                        damage=optional(lambda d:self.number(image,self.stat_box(x,stat_y+d,True)),
                                        (self.DAMAGE_RISE,)+offsets if self.GREY_PLAYED and side==1 else offsets)
                        if stars is None and (power is None or damage is None):
                            raise RecognitionError("Evolution stars could not be counted")
                        evo=self.catalog.star_catalog.resolve(text,stars=stars,power=power,damage=damage)
                        if (self.GREY_PLAYED and evo is None and not text.strip()
                                and power is not None and damage is not None):
                            # "OZZY" scored too low at every look: round 1 went
                            # without advice (live, 24 Dec 2026). A faint title
                            # will do when it spells a card with these numbers.
                            for picture in (self._at_full_size(image),image):
                                faint=self.title(picture,(x-.055,name_y-.02,x+.065,name_y+.08),.3)
                                named=self.catalog.star_catalog.resolve(faint,stars=stars,power=power,damage=damage) if faint.strip() else None
                                if (named is not None and named.norm_name==normalize(faint)
                                        and (named.power,named.damage)==(power,damage)):
                                    text,evo=faint,named
                                    break
                        if (self.GREY_PLAYED and power is not None and damage is not None
                                and (evo is None or (evo.power,evo.damage)!=(power,damage))):
                            # Live, 13 Dec 2026: a long club name covered
                            # "Marmalady" ("ECR") and a pop-up read "Wave" over
                            # Nox Ld. The rest of the card still names it.
                            face=self.card_by_face(image,x,side,power,damage,stars)
                            known=self.initial_hand[side][i] if self.initial_hand is not None else None
                            if face is None and known is not None and (known.power,known.damage)==(power,damage):
                                hand.append(known)      # the card seen here before the pop-up
                                continue
                            if face is None and evo is not None:
                                # One number read wrong picks a level that
                                # contradicts the other: Gregor Ld 9/4 beside a
                                # lead read 1/4 and became his 9/5 (23 Dec 2026).
                                # Take the one level that fits what either number
                                # reads at any height.
                                def readings(is_damage):
                                    found=set()
                                    for d in offsets+((self.DAMAGE_RISE,) if side==1 and is_damage else ()):
                                        try:
                                            found.add(self.number(image,self.stat_box(x,stat_y+d,is_damage)))
                                        except RecognitionError:
                                            pass
                                    return found
                                powers,damages=readings(False),readings(True)
                                levels=[e for e in self.catalog.star_catalog.levels(evo)
                                        if e.power in powers and e.damage in damages]
                                if len(levels)==1:
                                    evo=levels[0]
                                    power,damage=evo.power,evo.damage       # settled
                            evo=face or evo
                        if self.GREY_PLAYED and evo is not None:
                            # Stars on a special frame sit on the art, without
                            # their dark bar, and can be miscounted (A. Li-Huo,
                            # live 13 Dec 2026: 1 for 2); its ability settles it.
                            evo=self.catalog.star_catalog.by_ability(
                                evo,lambda:[self.card_text(image,x,side,d) for d in (0,self.SELECTED_DROP,-self.SELECTED_DROP)])
                        if evo is not None and any(seen is not None and seen!=printed for seen,printed in
                                                   ((power,evo.power),(damage,evo.damage))):
                            doubted.append(evo.name)
                        if evo is not None:
                            c=evo.card
                        else:
                            if power is None or damage is None or stars is None:
                                raise RecognitionError(f"Unknown card {text!r} without complete stats")
                            c=self.catalog.identify(text,day,(power,damage,stars))
                    else:
                        stars=self.stars(image,x,star_y)
                        power=self.number(image,self.stat_box(x,stat_y))
                        damage=self.number(image,self.stat_box(x,stat_y,True))
                        c=self.catalog.identify(text,day,(power,damage,stars))
                hand.append(c)
            hands.append(tuple(hand))
            spent.append(tuple(used))
        hands=tuple(hands)

        if self.initial_hand is not None and not allow_mid_match and hands!=self.initial_hand:
            raise RecognitionError("Hand/order changed; start a fresh session for each match")
        if (self.GREY_PLAYED and previous is not None and self.initial_hand is not None
                and hands!=self.initial_hand):
            # A card identified only now was the same card last round.
            previous=replace(previous,players=tuple(
                replace(p,hand=tuple(new if old.clan=="Unknown" else old for old,new in zip(p.hand,hands[i])))
                if len(p.hand)==len(hands[i]) else p for i,p in enumerate(previous.players)))
        resources=self.read_resources(image)
        life=(resources["our_life"],resources["opponent_life"])
        pillz=(resources["our_pillz"],resources["opponent_pillz"])
        if previous is None and round_no==1 and (not (1<=life[0]<=30 and 1<=life[1]<=30) or not (0<=pillz[0]<=20 and 0<=pillz[1]<=20)):
            raise RecognitionError("Opening resources out of valid match range")
        if self.GREY_PLAYED and self.initial_hand is None:
            # The hand is fixed from here on, so look again before trusting a
            # doubtful card. A foil Wez Cr 2 stars 7/2 was taken for his 1 star
            # 2/1 all match, "100%" shown (live, 28 Dec 2026); EFC, 14 life
            # each, allows no 1-star card. Twice at most: a card can have changed.
            if round_no==1 and life==(14,14):
                doubted+=[c.name for hand in hands for c in hand if c.stars==1]
            if doubted and self._doubts<2:
                self._doubts+=1
                raise RecognitionError(f"{doubted[0]}: numbers and stars disagree; looking again")
            self._doubts=0
        used=tuple(tuple(i for i,n in enumerate(row) if n is not None) for row in spent)
        # The game can call round 1 "ROUND 2 / 4" (live, 26 Dec 2026): their
        # lead then looks played, grey with "x0", though nothing was paid or
        # lost and no card of ours is out. No advice was given that round.
        early_lead=()
        if previous is None:
            self._called_two,self._bar_lags=False,None
        if (self.GREY_PLAYED and round_no==2 and match and not used[0] and len(used[1])<=1
                and ((previous is None and life[0]==life[1] and pillz==(12,12))
                     or (previous is not None and previous.round==1
                         and life==tuple(p.life for p in previous.players)
                         and pillz==tuple(p.pillz for p in previous.players)))):
            round_no=self.round_seen=self.round_now=1
            self._called_two=True
            early_lead=used[1]
            used=((),())
            spent=[tuple(None for _ in row) for row in spent]
        # The Dec 2026 client leaves the last round's winning card in colour
        # until the next round is played: one grey card short on that side.
        pending=[False,False]
        if self.GREY_PLAYED and previous is not None:
            fixed=list(used)
            for i in range(2):
                if len(used[i])!=round_no-2 or not set(used[i])<=set(previous.players[i].used):
                    continue
                if round_no==previous.round and len(previous.players[i].used)==round_no-1:
                    # Already worked out on an earlier frame of this round.
                    fixed[i]=tuple(previous.players[i].used)
                elif round_no==previous.round+1 and set(used[i])==set(previous.players[i].used):
                    pending[i]=True
            used=tuple(fixed)
        if any(len(row)!=round_no-1-pending[i] for i,row in enumerate(used)):
            raise RecognitionError("Played-card overlays disagree with round number")
        # Keep them in the order they were played: "After:" abilities look at
        # the last one. Two new ones on a side (read from mid-match): unknown.
        kept=[[c for c in p.used if c in used[i]] for i,p in enumerate(previous.players)] if previous else [[],[]]
        added=[[c for c in used[i] if c not in kept[i]] for i in range(2)]
        ordered=(previous is None or getattr(self,"_ordered",True)) and all(len(a)<=1 for a in added)
        used=tuple(tuple(kept[i]+added[i]) for i in range(2))
        last=(None,None)
        running=((),())
        inferred=doubtful=()
        leader=0
        observed=None
        # Set by VOD readers for an "OPPONENT'S TURN" board read before the
        # opponent has chosen: they lead, and no lead card is shown yet.
        awaiting=getattr(self,"_opponent_to_lead",False)
        lifted=self.opponent_lead(image,hands,used,raised_titles)
        # The bar under last round's bets says who went first. Right even
        # when that round's board never showed their lead.
        went_first=set()
        before=(previous.players if previous and previous.round==round_no-1 else None)
        latest=[set(used[side][round_no-2:]) if round_no>1 else set() for side in range(2)]
        if self.GREY_PLAYED and ordered:
            went_first={(side==0)==lead for side in range(2)
                        for i in latest[side]&set(used[side]) if spent[side][i] is not None and spent[side][i]>=0
                        for lead in (self.printed_lead(image,self.CENTERS[i],side),) if lead is not None}
        if lifted and went_first=={False}:
            # They led last round, so this one is ours: the mouse over a column
            # lifts its cards a little too (live, 21 Dec 2026: Mimmo taken for
            # their lead, and every later round had the lead the wrong way; 23 Dec:
            # Dark Vryer two seconds into round 3).
            lifted=[]
        if len(lifted)>1:
            raise RecognitionError("Multiple opponent lead candidates")
        if lifted:
            if awaiting:
                raise RecognitionError("Opponent's turn but a lead card is shown")
            leader,observed=1,lifted[0]
        if early_lead:
            leader,observed=1,early_lead[0]
        if awaiting:
            leader=1
            left=[i for i in range(len(hands[1])) if i not in used[1]]
            if round_no==4 and len(left)==1:
                observed=left[0]          # nothing else they could lead
        if before and len(went_first)==1 and previous.leader!=(0 if went_first=={True} else 1):
            previous=replace(previous,leader=1-previous.leader)
        if (hidden_round and round_no==previous.round+1 and self.GREY_PLAYED
                and life==tuple(p.life for p in previous.players) and pillz[1]==previous.players[1].pillz):
            # Our card, lifted on its way to the stake panel, hides "ROUND n"
            # and the card beside it, and their raised lead looks played too: a
            # round 3 still open passed for round 4 (live, 24 Dec 2026: a row
            # with no bids, and neither round recorded). Nothing has been paid
            # or lost, so wait for a frame that prints its round.
            return None
        if previous:
            new=[set(used[i])-set(previous.players[i].used) for i in range(2)]
            if round_no==previous.round:
                lag=getattr(self,"_bar_lags",None)
                if lag and round_no==2 and pillz[0]==lag[0]:
                    pillz=(lag[1],pillz[1])
                last=tuple(p.last_won for p in previous.players)
                running=tuple(p.effects for p in previous.players)
                if leader!=previous.leader:
                    if not allow_mid_match:
                        raise RecognitionError("Initiative recognition changed within a round")
                    if previous.leader==1:
                        # The opponent's raised lead is hidden in this frame.
                        return None
            elif round_no==previous.round+1 and (submitted or (allow_mid_match and all(len(s)==1 or pending[i] for i,s in enumerate(new)))):
                if self.GREY_PLAYED and previous.leader==0 and observed is None and not awaiting:
                    # They should lead, yet it is our turn and no card is up.
                    # On one frame that is an animation. If it stays, their
                    # lead was missed last round and the first move is ours
                    # (live, 13 Dec 2026: 30 seconds of round 2 without advice).
                    seen=getattr(self,"_no_lead",(0,0))
                    self._no_lead=(round_no,seen[1]+1 if seen[0]==round_no else 1)
                    # Unless the bars show we did lead last round: then their
                    # card is up and only its name could not be read.
                    if self._no_lead[1]>=3 and went_first!={True}:
                        previous=replace(previous,leader=1)
                leader=1-previous.leader
                if awaiting and leader!=1:
                    raise RecognitionError("Opponent's turn but we hold the initiative")
                if leader==1 and observed is None and not awaiting:
                    if allow_mid_match:
                        return None
                    raise RecognitionError("Opponent lead has not been identified")
                if (any(len(s)!=1 and not pending[i] for i,s in enumerate(new))
                        or (not allow_mid_match and submitted.card not in new[0])):
                    raise RecognitionError("Unexpected card transition")
                def cards(side):
                    if not pending[side]:
                        return tuple(new[side])
                    # The winner still in colour. The opponent's lead of last
                    # round was seen on that round's board; otherwise any card
                    # of that hand not yet played (and not their new lead).
                    seen=getattr(self,"_leads_seen",{}).get(previous.round)
                    if side==1 and previous.leader==1 and seen is not None:
                        return (seen,)
                    return tuple(j for j in range(len(hands[side]))
                                 if j not in used[side] and not (side==1 and j==observed))
                def bids(side,index,strict):
                    # A greyed card does not show its bid. First try the bids
                    # the pillz change allows (with or without Fury), then
                    # every bid the player could afford.
                    if pending[side] or spent[side][index]==UNREAD_SPEND or spent[side][index]>previous.players[side].pillz:
                        if strict:
                            change=previous.players[side].pillz-pillz[side]
                            return tuple(b for b in (change,change-3) if 0<=b<=previous.players[side].pillz)
                        return range(previous.players[side].pillz+1)
                    return (spent[side][index],)
                def fit(strict,only=None):
                    found=[]
                    for our_index in cards(0) if only is None else only[:1]:
                        if allow_mid_match:
                            # The Advisor never clicks, so read what was actually
                            # played from our own dimmed card; Fury is inferred below.
                            ours=[Move(our_index,bid,fury) for bid in bids(0,our_index,strict) for fury in (False,True)]
                        else:
                            ours=[submitted]
                        for op_index in cards(1) if only is None else only[1:]:
                            for our_move,fury,their_bid in ((m,f,b) for m in ours for f in (False,True) for b in bids(1,op_index,strict)):
                                try:
                                    after=resolve(previous,our_move,Move(op_index,their_bid,fury))
                                except ValueError:
                                    continue
                                found.append((our_move.card,op_index,our_move.pillz,their_bid,after))
                    return found
                if getattr(self,"_called_two",False) and previous.round==1 and allow_mid_match:
                    # The same bug: pillz our round-1 card gave back are ours,
                    # but the bar shows them only once the stake panel opens
                    # (live: 10 for 12 on 26 Dec 2026, 7 for 11 on the 27th).
                    # Only when the bar is exactly what our bet left, and every
                    # bet that fits their side gives us the same total.
                    due=set()
                    for ours,theirs in ((o,t) for o in cards(0) for t in cards(1)):
                        for bid,fury in ((b,f) for b in bids(0,ours,True) for f in (False,True)):
                            if previous.players[0].pillz-bid-3*fury!=pillz[0]:
                                continue
                            for their_bid,their_fury in ((b,f) for b in bids(1,theirs,True) for f in (False,True)):
                                try:
                                    after=resolve(previous,Move(ours,bid,fury),Move(theirs,their_bid,their_fury))
                                except ValueError:
                                    continue
                                if tuple(p.life for p in after.players)==life and after.players[1].pillz==pillz[1]:
                                    due.add(after.players[0].pillz)
                    if len(due)==1 and max(due)>pillz[0]:
                        self._bar_lags=(pillz[0],max(due))
                        pillz=(max(due),pillz[1])
                # The same round transition is read on every frame of a turn:
                # the search (seconds when bids are unknown) is done once.
                key=(previous,life,pillz,used,observed,tuple(pending),tuple(map(tuple,spent)))
                cache=getattr(self,"_fit_cache",None)
                if cache is not None and cache[0]==key:
                    found=cache[1]
                else:
                    found=fit(True)
                    if not any(tuple(p.life for p in a.players)==life and tuple(p.pillz for p in a.players)==pillz for *_,a in found):
                        found=fit(False)
                    if self.GREY_PLAYED:
                        # The bids the change in pillz suggests come first, but
                        # a card can give pillz back: 1 with Fury was recorded
                        # where "x6" was printed and 4 of the 5 had come back
                        # (live, 24 Dec 2026). Now that the cards are known,
                        # every bid counts before one is the only fit.
                        met={f[:2] for f in found if tuple(p.life for p in f[-1].players)==life
                             and tuple(p.pillz for p in f[-1].players)==pillz}
                        if len(met)==1:
                            only=next(iter(met))
                            if any(pending[i] or spent[i][only[i]]==UNREAD_SPEND for i in range(2)):
                                found=[f for f in found if f[:2]!=only]+fit(False,only)
                    self._fit_cache=(key,found)
                matches=[]
                candidates=[f[-1] for f in found]
                fits=[f for f in found if tuple(p.life for p in f[-1].players)==life
                      and tuple(p.pillz for p in f[-1].players)==pillz]
                unsure=({(side,f[side]) for f in fits for side in range(2) if spent[side][f[side]]==UNREAD_SPEND}
                        if self.GREY_PLAYED else ())
                unsure={(side,i):self.leaning_bet(image,self.CENTERS[i],side) for side,i in unsure}
                if len({f[:4] for f in fits})>1:
                    # Several bids give this life and pillz (7, or 4 with Fury).
                    # A label whose number two digits fit nearly equally ("x8",
                    # or "x3") settles it when the likelier one is among them
                    # (live, 23 Dec 2026: three rounds with their bid unread).
                    leaning=[f for f in fits if all(unsure.get((side,f[side]),f[2+side])==f[2+side] for side in range(2))]
                    if len({f[:4] for f in leaning})==1:
                        fits=leaning
                fitted=set()
                for our_card,op_card,our_bid,their_bid,after in fits:
                    matches.append(tuple(p.last_won for p in after.players))
                    running=tuple(p.effects for p in after.players)
                    fitted.add((our_card,op_card,our_bid,their_bid))
                if any(pending):
                    played={(o,t) for o,t,_,_ in fitted}
                    if len(played)!=1:
                        raise RecognitionError("Last round's winning card is not identified yet")
                    our_index,op_index=next(iter(played))
                    used=tuple(used[i]+(() if (our_index,op_index)[i] in used[i] else ((our_index,op_index)[i],)) for i in range(2))
                    candidates=[a for o,t,_,_,a in found if (o,t)==(our_index,op_index)]
                else:
                    our_index,op_index=(next(iter(s)) for s in new)
                if len(fitted)==1:
                    # One card and bid pair fits the HUD: that is what was played.
                    # Unless its label looks like another number: then something
                    # else was misread or not known (joined mid-match), and the
                    # bid stays unread.
                    _,_,ours_bid,theirs_bid=next(iter(fitted))
                    spent=[list(row) for row in spent]
                    for side,card,bid in ((0,our_index,ours_bid),(1,op_index,theirs_bid)):
                        doubted=unsure.get((side,card)) not in (None,bid)
                        if spent[side][card]!=bid:
                            inferred+=() if doubted else (side,)
                            doubtful+=(side,) if doubted else ()
                        spent[side][card]=UNREAD_SPEND if doubted else bid
                    spent=[tuple(row) for row in spent]
                elif self.GREY_PLAYED and fitted:
                    # One side's bid may be the same in every fit.
                    spent=[list(row) for row in spent]
                    for side,card in ((0,our_index),(1,op_index)):
                        agreed={f[2+side] for f in fitted}
                        if len(agreed)==1 and spent[side][card] in (None,UNREAD_SPEND):
                            if unsure.get((side,card)) in (None,*agreed):
                                spent[side][card]=next(iter(agreed))
                                inferred+=(side,)
                            else:
                                doubtful+=(side,)
                    spent=[tuple(row) for row in spent]
                if not matches and candidates:
                    # Running effects (Poison, Heal, Dope...) are not drawn on the
                    # board; keep the engine's view from the no-Fury candidate.
                    running=tuple(p.effects for p in candidates[0].players)
                if not matches or len(set(matches))!=1:
                    if self.catalog.star_catalog is not None:
                        # Unmodeled bespoke abilities (e.g. Killshot, Poison, Consume)
                        # can shift live life/pillz vs the core engine; trust live HUD values.
                        our_lost=previous.players[0].life-life[0]
                        opp_lost=previous.players[1].life-life[1]
                        if opp_lost>0 and our_lost<=0:
                            last=(True,False)
                        elif our_lost>0 and opp_lost<=0:
                            last=(False,True)
                        else:
                            last=(None,None)
                        # Fits with different winners leave different effects.
                        running=next((tuple(p.effects for p in f[-1].players) for f in fits
                                      if tuple(p.last_won for p in f[-1].players)==last),running)
                    else:
                        raise RecognitionError("Live life/pillz do not reconcile with the engine; stopping")
                else:
                    last=matches[0]
            elif not allow_mid_match:
                raise RecognitionError("Missed a round; cannot reconstruct public state safely")
        elif round_no!=1 and not allow_mid_match:
            raise RecognitionError("Start recognition at round 1 before any card is played")
        if previous is None and round_no>1 and not any(running):
            # Started mid-match: the engine never saw running effects begin,
            # but the game draws them as badges (e.g. "+1 HEAL - MAX 15").
            running=self.effect_badges(image,hands,used)
            running=self.green_drains(running,hands,used)
        if previous is None or round_no==1:
            self.start_resources=(life,pillz)
        start=getattr(self,"start_resources",None)
        players=tuple(Player(hands[i],life[i],pillz[i],used[i],last[i],running[i],
                             start[0][i] if start else None,start[1][i] if start else None)
                      for i in range(2))
        state=State(players,leader,round_no,day)
        self.initial_hand=hands
        self._no_lead=(0,0)
        self._ordered=ordered
        # Opponent leads seen, by round, for the next round (see `pending`).
        if round_no==1 or getattr(self,"_leads_seen",None) is None:
            self._leads_seen={}
        if observed is not None:
            self._leads_seen[round_no]=observed
        # A bid still unknown is stored as unknown (None) for the recorder.
        spent=tuple(tuple(None if n==UNREAD_SPEND else n for n in row) for row in spent)
        lag=getattr(self,"_bar_lags",None) if round_no==2 else None
        return Board(state,observed,seconds,spent,inferred,doubtful,lag)


# Both players' life at the start tells the mode, whatever the popup was left on:
# all 1,354 EFC matches seen up to 28 Dec 2026 began at 14, all 96 tournament
# matches at 12, all 16 against the game's AI at 15.
MODE_BY_LIFE={14:"efc",12:"tourney",15:"training"}


class VisionSession:
    """Single-match, single-action-per-frame state machine. Defaults to inspect."""
    def __init__(self, reader=None, execute=False, iterations=500, clock=time.monotonic, mode="training", advisor=False, calibration=None, recorder=None, players=None):
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported mode: {mode!r}")
        self.reader=reader or CanvasReader()
        self.execute=execute
        self.advisor=advisor
        self.mode=mode
        self.iterations=iterations
        self.session_id=uuid.uuid4().hex
        self.state=None
        self.submitted=None
        self.pending=None
        self.phase="board"
        self.remaining=0
        self.base_attack=None
        self.expected_attack=None
        self.awaiting_round=None
        self.panel_power=None
        self.panel_damage=None
        self.clock=clock
        self.board_candidate=None
        self.board_candidate_at=None
        self.panel_candidate=None
        self.panel_candidate_at=None
        # Only user-saved calibration (see calibration.load_saved_calibration).
        self.calibration=calibration
        # Optional MatchRecorder: logs what each opponent actually played.
        self.recorder=recorder
        # Optional PlayerBook: who each opponent was, and what they did before.
        self.players=players
        self._versus_ai=False
        self._finished=False
        self.fury_on=False
        self.expected_damage=None
        self._min_attempts=0
        self._fury_attempts=0

    def _advised(self,rec,state,observed):
        """The advice as the HUD gets it, with what it does in this round."""
        said={**rec.to_dict(),"round":state.round}
        try:
            outlook=round_outlook(state,0,Move(rec.card_index,rec.pillz,rec.fury),observed)
        except Exception:
            outlook=None        # an extra line must never cost the advice
        if outlook is not None:
            said["outlook"]=outlook
        return said

    def note_opponent(self,image):
        """Advisor, once a frame is answered: read who this match is against,
        until two frames agree, and keep it. Never delays the advice."""
        if (self.players is None or not self.advisor or self.execute or self.state is None or self._finished
                or self._versus_ai
                or getattr(self,"_rival",None) or not hasattr(self.reader,"opponent_name")):
            return
        looks=getattr(self,"_rival_looks",[])
        if len(looks)>=8:
            return
        who=self.reader.opponent_name(image)
        if who is not None:
            from .players import name_key
            if any(name_key(who[0])==name_key(w[0]) for w in looks if w):
                self._rival=who
                self.players.note(self.session_id,*who)
                self.players.load(again=True)   # now, not while advice is awaited
        self._rival_looks=looks+[who]

    def _with_rival(self,res):
        """What this opponent did before, as a note beside the advice."""
        rival,advice=getattr(self,"_rival",None),res.get("recommendation")
        if not rival or not advice or self.players is None or self.state is None or self._finished:
            return res
        key=(self.session_id,self.state,getattr(self,"observed",None))
        try:
            if getattr(self,"_rival_note",(None,))[0]!=key:
                self._rival_note=(key,self.players.about(*rival,self.state,key[2],but=self.session_id))
        except Exception:
            self._rival_note=(key,None)         # a note must never cost the advice
        note=self._rival_note[1]
        return {**res,"recommendation":{**advice,"rival":note}} if note else res

    def _mode_from_life(self,state):
        """Advisor: the mode, from the board a match opens on."""
        if not self.advisor or self.execute or state.round!=1:
            return
        life={p.life for p in state.players}
        mode=MODE_BY_LIFE.get(next(iter(life))) if len(life)==1 else None
        if mode is not None:
            self.mode=mode
            self._versus_ai=mode=="training"    # not a person to keep notes on

    def pictures_missed(self,seconds):
        """The bridge, before a frame that comes long after the last one (the
        player looked at another window): the board may be another match's."""
        if self.advisor and self.state is not None:
            self._pause,self._pause_looks=seconds,0

    PAUSE_RESULT=100    # seconds
    RESULT_LOOKS=3      # at a result screen that shows neither title nor lives yet
    SAME_HANDS=6        # of the 8 titles
    PAUSE_LOOKS=3

    def _after_pause(self,image,board_shown):
        """Whether to read on after such a pause. The run used to start afresh
        after a minute: twice on 26 Dec 2026 the match under way lost its
        result, a round, and what earlier rounds left running."""
        if not board_shown:
            return False
        import difflib
        same=read=0
        for side,(name_y,*_) in enumerate(self.reader.CARD_ROWS):
            for i,card in enumerate(self.state.players[side].hand):
                x=self.reader.CENTERS[i]
                text=((self.reader.raised_title(image,x,.8) or self.reader.title(image,(x-.055,name_y-.02,x+.065,name_y+.08),.8))
                      if side==1 else self.reader.card_name(image,x,name_y,side,.8))
                read+=len(normalize(text or ""))>=3
                same+=difflib.SequenceMatcher(None,normalize(text or ""),normalize(card.name)).ratio()>=.75
        if same>=self.SAME_HANDS:
            self._pause=None
            return True
        self._pause_looks+=1
        if self._pause_looks>=self.PAUSE_LOOKS or (read>=7 and same<=4):
            self._end_match()
            self._next_match()
            return True
        return False

    def _note_round3_hud(self,image):
        """Advisor, after a board was read: HUD readings of frames with no
        stake panel open, so our pillz are not yet lowered by a round-4
        stake (see _last_round_lead), and what the clash screen shows."""
        state=self.state
        if not (self.advisor and state is not None and hasattr(self.reader,"read_resources")):
            return
        clash,strips=self._clash_screen(image)
        if state.round<3:
            # A knock-out can end the match here too: only the clash screen and
            # the three frames after it are worth a HUD reading.
            got=getattr(self,"_clash_reads",None)
            got=got[1] if got is not None and got[0]==state else []
            if not clash and not any(r[3] for r in got[-3:]):
                return
        try:
            hud=self.reader.read_resources(image)
        except (RecognitionError,ValueError):
            hud=None
        self._note_clash(hud,strips,clash)
        if hud is None:
            return
        # Every reading after the last board read, for the match's last
        # round (see _record_final).
        final=getattr(self,"_final_huds",None)
        if final is None or final[0]!=state:
            final=(state,set())
            self._final_huds=final
        final[1].add((hud["our_life"],hud["opponent_life"],hud["our_pillz"],hud["opponent_pillz"]))
        if (clash and state.round<4 and hasattr(self.reader,"clash_cards")
                and (hud["our_life"],hud["opponent_life"])==tuple(p.life for p in state.players)
                and getattr(self.reader,"round_seen",None) in (None,state.round)):
            pair=self.reader.clash_cards(image,[p.hand for p in state.players],[p.used for p in state.players])
            if pair is not None:
                got=getattr(self,"_clash_pairs",None)
                if got is None or got[0]!=state:
                    got=(state,set())
                    self._clash_pairs=got
                got[1].add(pair)
        if state.round!=3:
            return
        if ((hud["our_life"],hud["opponent_life"])==tuple(p.life for p in state.players)
                and hasattr(self.reader,"text")):
            # The round-3 reveal raises both cards played, theirs at the top
            # with its title above the others' (live, 21 Dec 2026: Cesare),
            # before any damage; a later reveal shows other lives.
            named=self._raised(image)
            if len(named)==1 and not (getattr(self.reader,"GREY_PLAYED",False)
                                      and self.reader._only_hovered(image,[p.hand for p in state.players],min(named))):
                got=getattr(self,"_round3_raised",None)
                if got is None or got[0]!=state:
                    got=(state,set())
                    self._round3_raised=got
                got[1].update(named)
        seen=getattr(self,"_round3_huds",None)
        if seen is None or seen[0]!=state:
            seen=(state,set())
            self._round3_huds=seen
        seen[1].add((hud["our_life"],hud["opponent_life"],hud["opponent_pillz"],hud["our_pillz"]))

    def _clash_screen(self,image):
        """Whether this is the clash ("VS") screen, and how many capsules each
        side's strip on it holds."""
        if not hasattr(image,"convert"):
            return False,(None,None)
        from .clash_strip import read,versus
        strips=read(image)
        return any(strips) or versus(image),strips

    def _note_clash(self,hud,strips,clash):
        """Per frame after the last board read: the HUD and the clash screen."""
        got=getattr(self,"_clash_reads",None)
        if got is None or got[0]!=self.state:
            got=(self.state,[])
            self._clash_reads=got
        got[1].append(((hud["our_life"],hud["opponent_life"]),(hud["our_pillz"],hud["opponent_pillz"]),strips,clash)
                      if hud else (None,None,strips,clash))

    def _clash_bids(self,before,fits,others=(),later=False):
        """The last round's fits that agree with the stakes its clash screen
        showed; all of them where that settles nothing or contradicts them.

        A whole strip gives the bid (its capsules less the free one); one
        still counting, at least that many. The HUD's pillz fall by all a side
        paid, Fury included, and nothing gives or takes any before the damage:
        while the board's own lives show, a side paid at least what is gone.
        That has to be read twice (it may still show after the damage). Once
        the "VS" is gone and those lives still stand, it paid just that: right
        for all 117 bids known of 23 and 24 Dec 2026 that could be checked.
        others: other boards the frames may belong to; with the same lives
        they cannot be told apart, and nothing is used. later: a later round
        is on, but its clash is still to come (_record_round3)."""
        got=getattr(self,"_clash_reads",None)
        start=tuple(p.life for p in before.players)
        if (got is None or got[0]!=self.state
                or any(tuple(p.life for p in o.players)==start for o in others)
                or (not others and not later and getattr(self.reader,"round_seen",None) not in (None,before.round))
                or any(tuple(p.life for p in f[3].players)==start for f in fits)):
            return fits
        # From the first strip on: before it our HUD follows the stake panel,
        # where a bid can still be lowered.
        first=next((i for i,r in enumerate(got[1]) if r[0]==start and r[3]),None)
        if first is None:
            return fits
        reads=got[1][first:]
        shown=[r for r in reads if r[0]==start]
        last=max(i for i,r in enumerate(reads) if r[3])
        over=next((r for r in reads[last+1:] if r[0] is not None),None)
        for side in range(2):
            strips=[r[2][side] for r in shown if r[2][side] is not None]
            whole=[count for count,done in strips if done]
            least=max((count for count,_ in strips),default=1)-1
            have=before.players[side].pillz
            falls=[have-r[1][side] for r in shown if r[1][side]<=have
                   and sum(o[1] is not None and o[1][side]==r[1][side] for o in reads)>=2]
            paid=max(falls,default=0)
            exact=whole[0]-1 if whole and len(set(whole))==1 and whole[0]-1==least else None
            if side==0 and exact is not None and exact<paid and len(whole)<2:
                # Our strip has no "?": Fury, or caught before it was full.
                # Seen twice, or not used.
                exact=None
            kept=[f for f in fits
                  if (f[1+side].pillz>=least if exact is None else f[1+side].pillz==exact)
                  and f[1+side].pillz+3*f[1+side].fury>=paid]
            if over is not None and over[0]==start:
                kept=[f for f in kept if f[1+side].pillz+3*f[1+side].fury==have-over[1][side]]
            fits=kept or fits
        return fits

    def _clash_pair(self):
        """(ours, theirs) as the clash after the last board read named them,
        when it named one pair only, and their lead was not read otherwise;
        else None."""
        got=getattr(self,"_clash_pairs",None)
        if got is None or got[0]!=self.state or len(got[1])!=1:
            return None
        pair,=got[1]
        led=getattr(self,"observed",None) if self.state.leader==1 else None
        return pair if led in (None,pair[1]) else None

    def _raised(self,image):
        """The opponent's unplayed cards whose title stands raised."""
        theirs=self.state.players[1]
        if hasattr(self.reader,"raised_names"):
            return self.reader.raised_names(image,theirs.hand,theirs.used)
        raised=normalize(self.reader.text(image,(.1,.065,.97,.125),.5))
        return {i for i in range(len(theirs.hand)) if i not in theirs.used
                and normalize(theirs.hand[i].name) in raised}

    PANEL_ROUND=(.72,.26,.86,.325)      # "ROUND n/4" on top of the stake panel

    def _last_round_lead(self,image):
        """Advisor: with one card left in round 4 the game skips the YOUR
        TURN board and opens the stake panel at once, whoever leads, so only
        the bid is left to advise. Work out the round-4 board from the
        round-3 board already read: every round-3 play is resolved by the
        engine and kept only if it gives the lives and opponent pillz on the
        HUD, our pillz as a HUD showed them before the panel opened (the
        panel's HUD has our stake taken off), and our last card named on the
        panel. When they lead round 4, their last card is the raised one;
        where its title is read above the panel it must match (live, 16 Dec
        2026: Dark Carlos led round 4 and no advice was given). Advice is
        given only when every surviving board leads to the same move;
        otherwise none (no guess). When exactly one round-3 play fits, that
        round is recorded too, marked as rebuilt."""
        state=self.state
        if state is None or state.round!=3 or not hasattr(self.reader,"read_resources"):
            return None
        printed=re.search(r"round([1-4])4",normalize(self.reader.text(image,self.PANEL_ROUND,.5))) if hasattr(self.reader,"text") else None
        if printed and printed[1]!="4":
            # Round 3's own panel. A 0 bet each way can leave every number as
            # it was, and then our card on the panel passed for the last one
            # (twice live, 28 Dec 2026: a round 4 that never was).
            return None
        try:
            hud=self.reader.read_resources(image)
        except (RecognitionError,ValueError):
            return None
        if (hud["our_life"],hud["opponent_life"])!=tuple(p.life for p in state.players):
            self.reader.round_seen=4        # round 3 is over: its advice is too
        title=normalize(self.reader.text(image,(.12,.08,.55,.3),.8)) if hasattr(self.reader,"text") else ""
        # A raised card's title sits above the other cards' (y about .09
        # against .155), clear of the panel.
        named=sorted(self._raised(image)) if hasattr(self.reader,"text") else []
        # Our pillz before any stake: from frames after round 3 with no panel
        # open that show the same lives and opponent pillz. Unknown (None)
        # unless exactly one value was seen.
        seen=getattr(self,"_round3_huds",None)
        free={r[3] for r in (seen[1] if seen and seen[0]==state else ())
              if r[:3]==(hud["our_life"],hud["opponent_life"],hud["opponent_pillz"]) and r[3]>=hud["our_pillz"]}
        our_pillz=free.pop() if len(free)==1 else None
        # Their round-3 card: read on the board when they led, else as raised
        # on the reveal (see _note_round3_hud), when only one was.
        observed=getattr(self,"observed",None) if state.leader==1 else None
        revealed=getattr(self,"_round3_raised",None)
        if observed is None and revealed is not None and revealed[0]==state and len(revealed[1])==1:
            observed=next(iter(revealed[1]))
        pair=self._clash_pair()         # better still: both named on the clash screen
        if observed is None and pair is not None:
            observed=pair[1]
        key=(state,tuple(sorted(hud.items())),title,tuple(named),our_pillz,observed,pair)
        cache=getattr(self,"_lead_cache",None)
        if cache is not None and cache[0]==key:
            return cache[1]
        result=None
        ours,theirs=state.players
        boards={}
        fits=[]
        unused=[i for i in range(len(theirs.hand)) if i not in theirs.used]
        for a in [i for i in range(len(ours.hand)) if i not in ours.used]:
            last=[i for i in range(len(ours.hand)) if i not in ours.used and i!=a]
            if len(last)!=1:
                return None
            # The panel caught while it opens still shows other titles: then
            # the clash says which card is left, unless the panel names the other.
            there=normalize(ours.hand[last[0]].name) in title
            if title and not there and (pair is None or normalize(ours.hand[a].name) in title):
                continue
            if pair is not None and a!=pair[0]:
                continue
            for b in [i for i in range(len(theirs.hand)) if i not in theirs.used
                      and (observed is None or i==observed)]:
                for f0 in (False,True):
                    for n0 in range(ours.pillz-3*f0+1):
                        for f1 in (False,True):
                            for n1 in range(theirs.pillz-3*f1+1):
                                try:
                                    after=resolve(state,Move(a,n0,f0),Move(b,n1,f1))
                                except ValueError:
                                    continue
                                p0,p1=after.players
                                if not (after.round==4 and not after.terminal
                                        and p0.life==hud["our_life"] and p1.life==hud["opponent_life"]
                                        and p1.pillz==hud["opponent_pillz"]
                                        and (p0.pillz==our_pillz if our_pillz is not None else p0.pillz>=hud["our_pillz"])):
                                    continue
                                # They lead round 4 with their last card.
                                lead=None
                                if after.leader==1:
                                    left=[i for i in unused if i!=b]
                                    if len(left)!=1 or (named and named!=left):
                                        continue
                                    lead=left[0]
                                boards[after]=lead
                                fits.append((Move(a,n0,f0),Move(b,n1,f1),after))
        self._lead_boards=(state,list(boards))
        if boards:
            moves={}
            for board,lead in boards.items():
                rec=recommend_move(board,side=0,observed_card=lead,mode=self.mode)
                moves[(rec.card_index,rec.pillz,rec.fury)]=rec
            if len(moves)==1:
                rec=next(iter(moves.values()))
                self.reader.round_seen=4
                board=next(iter(boards))
                self._last_recommendation=self._advised(rec,board,boards[board]) if len(boards)==1 else {**rec.to_dict(),"round":4}
                result={"status":f"Advisor: {rec.reason}","round":4,
                        "cards":[[c.name for c in p.hand] for p in board.players],
                        "board":board_summary(board,boards[board]),
                        "recommendation":self._last_recommendation,"action":None}
        self._record_round3(fits)
        self._lead_cache=(key,result)
        return result

    def _record_round3(self,fits):
        """Round 3 rebuilt on the round-4 stake panel: recorded once, only
        when the cards and the board after it are the only fit. Fury is left
        unknown on a side where fits differ in it, and so is a bid the clash
        screen does not settle (live, 24 Dec 2026: their 5 pillz, or 2 with
        Fury, in a round they lost)."""
        state=self.state
        if (self.recorder is None or not fits
                or getattr(self,"_round3_recorded",None)==self.session_id):
            return
        if len({(o.card,t.card) for o,t,_ in fits})!=1 or len({a for _,_,a in fits})!=1:
            return
        open_=tuple(i for i in range(2) if len({f[i].pillz for f in fits})!=1)
        if open_:
            fits=[f[1:] for f in self._clash_bids(state,[(0,*f) for f in fits],later=True)]
        unread=tuple(i for i in range(2) if len({f[i].pillz for f in fits})!=1)
        settled=tuple(i for i in open_ if i not in unread)
        marks={**({"unread":unread} if unread else {}),**({"clash_read":settled} if settled else {})}
        fury=tuple(fits[0][i].fury if all(f[i].fury==fits[0][i].fury for f in fits) else None
                   for i in range(2))
        ours,theirs,after=fits[0]
        bids=[[None]*len(p.hand) for p in state.players]
        bids[0][ours.card]=None if 0 in unread else ours.pillz
        bids[1][theirs.card]=None if 1 in unread else theirs.pillz
        if self.recorder.round(self.session_id,self.mode,state,after,bids,
                               filled=True,fury_known=fury,**marks) is not None:
            self._round3_recorded=self.session_id

    def _record_final(self,result=None,lives=None,left=False):
        """Advisor: the match's last round, which no board follows. Rebuilt
        from the last board read (or the round-4 board worked out on the
        stake panel, when only one was) and what was read after it: HUD
        readings (lives and pillz) and the result screen's lives. Kept only
        when exactly one pair of cards, and one pair of lives, fits a reading
        in the engine and ends the match; a side's bid that several fits
        leave open is read off the clash screen (_clash_bids), or else
        stored unread (live, 21 Dec 2026: their 0, 1 or 2
        pillz all gave 15/2). A HUD reading whose lives are the board's own
        is skipped: the clash screen shows the bids taken off the pillz
        before any damage (live, 17 Dec 2026). result, when read, must
        agree. left: the opponent left, perhaps after a clash that ended
        nothing (live, 24 Dec 2026); then the result screen's lives must be
        read as well. Returns the recorded row or None."""
        state=self.state
        if (self.recorder is None or state is None
                or getattr(self,"_final_recorded",None)==self.session_id):
            return None
        seen=getattr(self,"_final_huds",None)
        huds=seen[1] if seen and seen[0]==state else set()
        if not huds and lives is None:
            return None
        befores=[state]
        lead=getattr(self,"_lead_boards",None)
        if state.round==3 and lead is not None and lead[0]==state and len(lead[1])==1:
            befores.append(lead[1][0])
        # Already written from their turn over the next board, when they left
        # there (live, 26 Dec 2026: two rounds logged twice).
        befores=[b for b in befores if getattr(self,"_recorded",None)!=(self.session_id,b.round)]
        # "After 4 rounds" or "K.O. in round 2" on the result screen says which
        # round was the last. Without that board there is nothing to rebuild.
        played=getattr(self,"_rounds_played",None)
        if played is not None:
            befores=[b for b in befores if b.round==played]
        pair=self._clash_pair()
        fits,by_lives=[],[]
        for k,before in enumerate(befores):
            start=tuple(p.life for p in before.players)
            options=[[Move(c,n,f) for c in range(len(p.hand)) if c not in p.used
                      for f in (False,True) for n in range(p.pillz-3*f+1)] for p in before.players]
            if before is state:
                # Which cards met, where the board or the clash screen said so
                # (a knock-out before round 4 leaves a choice).
                led=getattr(self,"observed",None) if state.leader==1 else None
                named=(pair[0] if pair else None, pair[1] if pair else led)
                options=[[m for m in side if card is None or m.card==card] for side,card in zip(options,named)]
            ends={}
            for o in options[0]:
                for t in options[1]:
                    try:
                        after=resolve(before,o,t)
                    except ValueError:
                        continue
                    if not after.terminal and not (left and lives is not None):
                        continue
                    us,them=(p.life for p in after.players)
                    if after.terminal and result is not None and final_value(after)!=(result=="victory"):
                        continue
                    key=(us,them,after.players[0].pillz,after.players[1].pillz)
                    ends.setdefault(key,[]).append((k,o,t,after))
            for hud in huds:
                if hud[:2]!=start:
                    fits.extend(ends.get(hud,()))
            if lives is not None:
                by_lives.extend(f for key,found in ends.items() if key[:2]==tuple(lives) for f in found)
        if lives is not None:
            # The HUD's pillz settle bids the lives alone leave open; the
            # printed lives then only have to agree.
            fits=([f for f in fits if tuple(p.life for p in f[3].players)==tuple(lives)]
                  if fits else by_lives)
        if (len({(k,o.card,t.card) for k,o,t,_ in fits})!=1
                or len({tuple(p.life for p in a.players) for *_,a in fits})!=1):
            return None
        k=fits[0][0]
        open_=tuple(i for i in range(2) if len({f[1+i].pillz for f in fits})!=1)
        fits=self._clash_bids(befores[k],fits,befores[:k]+befores[k+1:])
        unread=tuple(i for i in range(2) if len({f[1+i].pillz for f in fits})!=1)
        fury=tuple(fits[0][1+i].fury if all(f[1+i].fury==fits[0][1+i].fury for f in fits) else None
                   for i in range(2))
        k,ours,theirs,after=next(f for f in fits if all(fury[i] is None or f[1+i].fury==fury[i] for i in range(2)))
        before=befores[k]
        bids=[[None]*len(p.hand) for p in before.players]
        bids[0][ours.card]=None if 0 in unread else ours.pillz
        bids[1][theirs.card]=None if 1 in unread else theirs.pillz
        settled=tuple(i for i in open_ if i not in unread)
        entry=self.recorder.round(self.session_id,self.mode,before,after,bids,
                                  final=True,fury_known=fury,unread=unread,
                                  **({"clash_read":settled} if settled else {}))
        if entry is not None:
            self._final_recorded=self.session_id
        return entry

    def _watch_next(self,image,busy):
        """Advisor, idle: they lead the next round and "OPPONENT'S TURN" stands
        over its board, which shows how the last one ended. If they leave now,
        no YOUR TURN board follows and that round went unrecorded (twice live,
        23 Dec 2026). Kept for _end_match only; advice never uses it."""
        state=self.state
        if (self.recorder is None or state.round not in (1,2) or state.leader!=0
                or not hasattr(self.reader,"opponents_board")):
            return False
        got=getattr(self,"_next_board",None)
        spent=getattr(self,"_next_time",None)
        spent=spent[1] if spent is not None and spent[0]==state else 0
        # Other frames cost next to nothing; a board that will not read is
        # given up after 8 s in all.
        if got is not None and got[0]==state or spent>=8:
            return False
        began=time.monotonic()
        board=self.reader.opponents_board(image,state,busy)
        self._next_time=(state,spent+time.monotonic()-began)
        if board is None:
            return False
        self._next_board=(state,board)
        return True

    @staticmethod
    def _worked_out(board):
        """The recorder's marks for bids no label on this board gave."""
        marks={"inferred":getattr(board,"inferred",()),"unread":getattr(board,"doubtful",()),
               "bar_lags":getattr(board,"bar_lags",None)}
        return {k:v for k,v in marks.items() if v}

    def _record_last_seen(self):
        """At the end: the round only an OPPONENT'S TURN board showed finished."""
        got=getattr(self,"_next_board",None)
        if (got is None or got[0]!=self.state
                or getattr(self,"_recorded",None)==(self.session_id,self.state.round)):
            return
        board=got[1]
        if self.recorder.round(self.session_id,self.mode,self.state,board.state,board.spent,
                               single_read=True,**self._worked_out(board)) is not None:
            self._recorded=(self.session_id,self.state.round)

    def _end_match(self,result=None,lives=None,left=False):
        """Advisor: record the last round, then the result: as read, else
        from the lives the match ended on, as the last round left them or
        the result screen prints them (the result screen's title can sit
        under a contract popup, live 17 Dec 2026)."""
        if self.recorder is None or self.state is None or self._finished:
            return
        self._finished=True
        self._record_last_seen()
        if left and lives is not None:
            # They left before the clash: these are the lives it began with,
            # though some bids of a round 4 never played may give them too.
            boards=[self.state]
            lead=getattr(self,"_lead_boards",None)
            if lead is not None and lead[0]==self.state:
                boards+=lead[1]
            unplayed=any(tuple(p.life for p in b.players)==tuple(lives) for b in boards)
        else:
            unplayed=False
        entry=None if unplayed else self._record_final(result,lives,left)
        if result is None:
            if entry is not None:
                lives=tuple(side["life"] for side in entry["after"])
            if lives is not None:
                us,them=lives
                level=tie_value(self.state)         # Solomon wins on equal lives
                # Same lives after a last round that was played: "DRAW" (twice
                # live, 23 Dec 2026), not a match left at equal lives. The
                # screen's "After 4 rounds" says so too (live, 27 Dec 2026).
                result=("victory" if us>them or (us==them and level==1) else
                        "defeat" if us<them or level==0 else
                        "draw" if entry is not None or (not left and getattr(self,"_rounds_played",None)==4) else None)
        if result is not None:
            rank=getattr(self,"_rank",None)
            self.recorder.finish(self.session_id,self.mode,result,**({"left":True} if left else {}),**({"rank":rank} if rank else {}))

    def _note_opening(self,image):
        """Advisor, before a match's first board: the life and pillz it starts
        with. Whoever opens the stake panel at once never shows a round-1
        board (three times live, 24 Dec 2026)."""
        seen=getattr(self,"_opening",None)
        if seen is None:
            seen=self._opening=[]
        if len(seen)>=12 or not hasattr(self.reader,"read_resources"):
            return
        try:
            hud=self.reader.read_resources(image)
        except (RecognitionError,ValueError):
            return
        seen.append((hud["our_life"],hud["opponent_life"],hud["our_pillz"],hud["opponent_pillz"]))

    def _catch_up(self,image,board):
        """Advisor: a board that comes one round late (the player was quicker
        than the frames) still prints what was bet. Every way to play the
        missed round is run through the engine; when exactly one gives this
        board, its rounds are recorded, marked as filled, and the board gets
        the winner and the running effects a missed round leaves unknown."""
        now,state=board.state,self.state
        if now.round==2 and state is None:
            rounds=self._opening_round(image,board)
        elif state is not None and now.round==state.round+2:
            rounds=self._missed_rounds(image,board)
        else:
            return board
        if not rounds:
            return board
        end=rounds[-1][1]
        for before,after,moves in rounds:
            bids=[[None]*len(p.hand) for p in before.players]
            for side,move in enumerate(moves):
                bids[side][move.card]=move.pillz
            unread=[side for side,move in enumerate(moves) if self._label(image,board,side,move.card) is None]
            if len(unread)==1 and before.day is not None:
                # Worked out: the recorder finds it again, and marks it.
                bids[unread[0]][moves[unread[0]].card]=None
            if self.recorder is not None and getattr(self,"_recorded",None)!=(self.session_id,before.round):
                if self.recorder.round(self.session_id,self.mode,before,after,bids,filled=True) is not None:
                    self._recorded=(self.session_id,before.round)
        players=tuple(replace(p,last_won=e.last_won,effects=e.effects,start_life=e.start_life,start_pillz=e.start_pillz)
                      for p,e in zip(now.players,end.players))
        return replace(board,state=replace(now,players=players))

    def _led(self,image,side,card):
        """True or False: whether that played card went first, by the bar under
        its bet; None where that is not read."""
        if not hasattr(self.reader,"printed_lead"):
            return None
        return self.reader.printed_lead(image,self.reader.CENTERS[card],side)

    def _label(self,image,board,side,card):
        """The bet on that played card: as read, or the likelier of two digits,
        which the engine then has to confirm; None without either."""
        bid=board.spent[side][card]
        if bid is None and hasattr(self.reader,"leaning_bet"):
            bid=self.reader.leaning_bet(image,self.reader.CENTERS[card],side)
        return bid

    def _opening_round(self,image,board):
        """Round 1 from the round-2 board and the life and pillz seen before."""
        now=board.state
        cards=[p.used[0] if len(p.used)==1 else None for p in now.players]
        openings=set(getattr(self,"_opening",None) or ())
        if None in cards or not openings:
            return None
        bars={(side==0)==led for side,card in enumerate(cards)
              for led in (self._led(image,side,card),) if led is not None}
        if len(bars)==2:
            return None
        if bars:
            leader=0 if bars=={True} else 1
            if leader==now.leader:
                return None
        elif board.observed_card is not None:
            leader=0
        else:
            return None                 # their lead may be up and not seen
        labels=[self._label(image,board,side,card) for side,card in enumerate(cards)]
        if labels==[None,None]:
            return None
        fits={}
        for ours,theirs,p0,p1 in openings:
            before=State(tuple(Player(p.hand,life,pillz,start_life=life,start_pillz=pillz)
                               for p,life,pillz in zip(now.players,(ours,theirs),(p0,p1))),leader,1,now.day)
            bids=[range(p.pillz+1) if bid is None else (bid,) for bid,p in zip(labels,before.players)]
            for moves,after in self._outcomes(before,cards,bids):
                if self._same_board(after,now):
                    fits.setdefault((before,moves),after)
        if len({(before,tuple(m.pillz for m in moves)) for before,moves in fits})!=1 or len(set(fits.values()))!=1:
            return None
        (before,moves),after=next(iter(fits.items()))
        if hasattr(self.reader,"start_resources"):
            self.reader.start_resources=(tuple(p.life for p in before.players),tuple(p.pillz for p in before.players))
        return [(before,after,moves)]

    def _missed_rounds(self,image,board):
        """The two rounds between the last board read and this one."""
        from itertools import permutations
        start,now=self.state,board.state
        new=[[c for c in now.players[i].used if c not in start.players[i].used] for i in range(2)]
        if any(len(n)!=2 for n in new):
            return None
        led=[{c:self._led(image,side,c) for c in new[side]} for side in range(2)]
        def orders(side):
            for order in permutations(new[side]):
                # The bars say in which of the two rounds a card was played:
                # the lead changes hands every round.
                first=start.leader==side
                if all(led[side][c] in (None,first if k==0 else not first) for k,c in enumerate(order)):
                    yield order
        labels=[{c:self._label(image,board,side,c) for c in new[side]} for side in range(2)]
        if sum(bid is None for side in labels for bid in side.values())>2:
            return None                 # too much to work out
        def bids(side,card,most):
            bid=labels[side][card]
            return range(most+1) if bid is None else (bid,)
        observed=getattr(self,"observed",None) if start.leader==1 else None
        fits={}
        for ours in orders(0):
            for theirs in orders(1):
                if observed is not None and theirs[0]!=observed:
                    continue
                for first,middle in self._outcomes(start,(ours[0],theirs[0]),
                        [bids(side,(ours,theirs)[side][0],start.players[side].pillz) for side in range(2)]):
                    if middle.terminal:
                        continue
                    for second,end in self._outcomes(middle,(ours[1],theirs[1]),
                            [bids(side,(ours,theirs)[side][1],middle.players[side].pillz) for side in range(2)]):
                        if self._same_board(end,now):
                            fits[first,second]=(middle,end)
        if len(fits)!=1:
            return None
        ((first,second),(middle,end)),=fits.items()
        return [(start,middle,first),(middle,end,second)]

    @staticmethod
    def _outcomes(before,cards,bids):
        """((our move, their move), state after) for every bid and Fury choice."""
        for n0 in bids[0]:
            for n1 in bids[1]:
                for f0 in (False,True):
                    for f1 in (False,True):
                        moves=(Move(cards[0],n0,f0),Move(cards[1],n1,f1))
                        try:
                            yield moves,resolve(before,*moves)
                        except ValueError:
                            continue

    @staticmethod
    def _same_board(after,now):
        return (after.round==now.round and after.leader==now.leader
                and all((a.life,a.pillz)==(b.life,b.pillz) for a,b in zip(after.players,now.players)))

    def _next_match(self):
        """Advisor: the match is over; the next one gets its own match id."""
        self.session_id=uuid.uuid4().hex
        self._opening=self._rounds_played=None
        self.state=self.submitted=None
        self._finished=False
        self._last_recommendation=None
        self._rival,self._rival_looks,self._versus_ai=None,[],False
        self._pause=None
        self._unread=self._looked=0
        self.reader.round_seen=None
        self.board_candidate=self.board_candidate_at=None
        if hasattr(self.reader,"initial_hand"):
            self.reader.initial_hand=None

    def hand_point(self,index):
        key=f"hand_{index}"
        if self.calibration and key in self.calibration:
            pt=self.calibration[key]
            return float(pt["x"]),float(pt["y"])
        return self.reader.CENTERS[index],.69

    def stake_targets(self,image):
        locate=getattr(self.reader,"stake_targets",None)
        if locate is None:
            return stake_layout([],self.calibration)
        return locate(image,self.calibration)

    def reset_stability(self):
        """Require fresh agreement after a focus pause; retain action receipts."""
        self.board_candidate=None
        self.board_candidate_at=None
        self.panel_candidate=None
        self.panel_candidate_at=None

    def action(self,x,y,status):
        self.panel_candidate=None
        res = {"status":status,"action":{"type":"click","x":x,"y":y} if self.execute else None}
        if getattr(self, "_last_recommendation", None) is not None:
            res["recommendation"] = self._last_recommendation
        return res

    def _bet_just_placed(self,board):
        """The same round again, but with fewer of our pillz: our bet is paid
        while the banner still says YOUR TURN for a moment (live, 14 Dec 2026:
        it advised a 0-pillz card and recorded round 2 as starting with 0).
        The same reading twice in a row corrects a first one that was wrong,
        unless that one was itself read twice (live, 26 Dec 2026: the paid
        board stood still for two looks and was advised on)."""
        old,new=self.state,board.state
        lead=getattr(self,"_lead_boards",None)
        if (old is not None and old.round==3 and new.round==4 and lead is not None
                and lead[0]==old and len(lead[1])==1):
            # Round 4 was worked out on the stake panel, so its first board is
            # this one, with our bet gone from the pillz: the last round then
            # fitted nothing (live, 23 Dec 2026: 5 pillz read as 0).
            known=lead[1][0]
            if (new.players[0].pillz<known.players[0].pillz
                    and [(p.used,p.life) for p in new.players]==[(p.used,p.life) for p in known.players]
                    and new.players[1].pillz==known.players[1].pillz):
                self._paid_board=None
                return True
        if (old is None or new.round!=old.round or new.players[0].hand!=old.players[0].hand
                or [p.used for p in new.players]!=[p.used for p in old.players]
                or new.players[0].pillz>=old.players[0].pillz):
            self._paid_board=None
            steady=getattr(self,"_steady",None)
            self._steady=(new,steady[1]+1 if steady and steady[0]==new else 1)
            return False
        seen=(new,board.observed_card)
        steady=getattr(self,"_steady",None)
        if steady and steady[0]==old and steady[1]>=2:
            return True
        if getattr(self,"_paid_board",None)==seen:
            self._paid_board=None
            self._steady=(new,2)
            return False
        self._paid_board=seen
        return True

    def step(self,image):
        if self.execute or not self.advisor:
            return self._step(image)
        # Watching: one frame that reads as an impossible board must not end
        # the session, which would forget the match so far (live 16 Dec 2026,
        # "Used cards must match the round number" mid-match). Skip the frame.
        kept=(self.state,getattr(self,"observed",None))
        try:
            return self._with_rival(self._step(image))
        except RecognitionError:
            raise
        except ValueError as error:
            self.state,self.observed=kept
            return self._unreadable(error)

    def _advice(self):
        """The last advice, unless a later (or another match's) round is on."""
        advice=getattr(self,"_last_recommendation",None)
        seen=getattr(self.reader,"round_seen",None)
        if advice is None or None not in (seen,advice.get("round")) and advice["round"]!=seen:
            return None
        return advice

    def _with_advice(self,res):
        """The answer with this round's advice, or word to take an older one down."""
        advice=self._advice()
        if advice is not None:
            return {**res,"recommendation":advice}
        return {**res,"clear":True} if getattr(self,"_last_recommendation",None) is not None else res

    def look_ahead(self,image,busy=lambda: False):
        """Advisor, once a waiting frame is answered: the cards are often dealt
        seconds before the first YOUR TURN, so read them now. Only the OCR's
        memory keeps anything of it: board() reads the real frame as always,
        and finds the unchanged parts already read. Stops when `busy()`.
        During a match: see _watch_next. Before one, life and pillz are noted
        as well, for a round 1 that leaves no board (_catch_up)."""
        if self.advisor and not self.execute and self.phase=="board" and not busy():
            if self.state is None:
                self._note_opening(image)
        if self.advisor and not self.execute and self.state is not None and self.phase=="board":
            return self._watch_next(image,busy)
        if (not self.advisor or self.execute or self.state is not None or self.phase!="board"
                or getattr(self,"_looked",0)>=2 or getattr(self.reader,"initial_hand",None) is not None
                or not hasattr(self.reader,"look_ahead")):
            return False
        began=time.monotonic()
        done=self.reader.look_ahead(image,busy)
        # Two whole looks a match, or 8 s of cut-short ones: those still fill
        # the memory, but nothing new after five or so, and the opponent may
        # think for a minute and a half.
        self._looked=getattr(self,"_looked",0)+(1 if done else (time.monotonic()-began)/4)
        return done

    WARN_AFTER=3

    def _unreadable(self,error):
        """Advisor: a board that does not read. This round's advice stays up;
        an earlier round's does not, and after a few such frames the player is
        told (live 23 Dec 2026: round 2's card and its 86% stayed on screen
        through an unread round 3 that had a certain win)."""
        res={"status":f"Advisor: frame not readable ({error}); waiting","action":None}
        seen=getattr(self.reader,"round_seen",None)
        if self._advice() is not None or (self.state is not None and seen in (None,self.state.round)):
            return self._with_advice(res)
        res=self._with_advice(res)
        if seen!=getattr(self,"_unread_round",None):
            self._unread,self._unread_round=0,seen
        self._unread=getattr(self,"_unread",0)+1
        if self._unread>=self.WARN_AFTER:
            where=f"round {seen}" if seen else "this board"
            res["warning"]=f"Can't read {where}: no advice yet, play it yourself"
        return res

    def _step(self,image):
        # Avoid a full-screen detector pass before a complete round-board read.
        # Menus, results, login screens and stake panels retain full-screen OCR.
        round_scene=(self.phase=="board" and hasattr(self.reader,"round_scene")
                     and self.reader.round_scene(image))
        stake_hint=False
        if self.phase!="board" and isinstance(self.reader,CanvasReader):
            btn_text=self.reader.text(image,(.60,.64,.85,.72),.7)
            stake_hint="confirmthestake" in normalize(btn_text)
            if not stake_hint:
                # The panel can sit off the reference box; search the whole panel area.
                stake_hint=self.reader.stake_open(image)
            if not stake_hint and self.phase=="selected" and not getattr(self,"_panel_seen",False) and self.reader.round_scene(image):
                waits=getattr(self,"_panel_wait",0)
                if waits==1:
                    self._panel_wait=waits+1
                    card_name=self.state.players[0].hand[self.pending.card].name
                    return self.action(*self.hand_point(self.pending.card),
                                       f"Round {self.state.round}: retry select {card_name}")
                if waits<3:
                    self._panel_wait=waits+1
                    return {"status":"Waiting for stake panel to open", "action":None}
        text=("YOUR TURN" if round_scene else
              "CONFIRM THE STAKE" if stake_hint else
              self.reader.text(image,(0,0,1,1),.8))
        norm=normalize(text)
        # Not "BATTLE LOG" with a player's name after it that starts with "In":
        # that ended the run on two result screens (live, 24 Dec 2026).
        if "login" in norm.replace("battlelog"," ") or "playasguest" in norm:
            raise RecognitionError("Game requires sign-in; no login is automated")
        title=("victory" if "victory" in norm else "defeat" if "defeat" in norm else None)
        # The "OPPONENT LEFT" box covers part of the result screen under it.
        gone=self.advisor and not self.execute and "opponentleft" in norm
        if gone and title is None:
            title="victory"
        paused=getattr(self,"_pause",None) if self.state is not None else None
        ended=gone or "playagain" in norm
        if paused is not None and ended and paused>=self.PAUSE_RESULT:
            # Time enough for a whole other match: whose result is this?
            self._finished=True
        elif paused is not None and not ended and not self._after_pause(image,round_scene):
            return {"status":"Waiting for a readable YOUR TURN board","action":None}
        if not ended and getattr(self,"_result_looks",0):
            # The result screen went before its lives could be read.
            self._result_looks=0
            if self.state is not None:
                self._end_match()
                self._next_match()
        if gone or "playagain" in norm and (title is not None
                                    or (self.advisor and not self.execute and "battlelog" in norm)):
            if self.advisor:
                lives=None
                played=re.search(r"(?:after|inround)([1-4])",norm)
                self._rounds_played=int(played[1]) if played else None
                if self.state is not None and not self._finished and hasattr(self.reader,"result_lives"):
                    try:
                        lives=self.reader.result_lives(image)
                    except (RecognitionError,ValueError):
                        lives=None
                    looks=getattr(self,"_result_looks",0)
                    if title is None and lives is None and looks<self.RESULT_LOOKS:
                        # Still moving in (live, 26 Dec 2026: a draw was lost).
                        self._result_looks=looks+1
                        return {"status":"Advisor: match ended; reading the result","action":None,"clear":True}
                self._result_looks=0
                self._rank=None
                if self.state is not None and not self._finished and hasattr(self.reader,"opponent_rank"):
                    self._rank=self.reader.opponent_rank(image)
                self._end_match(title,lives,gone)
            elif self.recorder is not None and self.state is not None and not self._finished:
                self._finished=True
                self.recorder.finish(self.session_id,self.mode,title)
            if self.advisor and not self.execute:
                # The Advisor never clicks: it keeps watching for the next
                # match instead of ending the run (no requeue either way).
                if self.state is not None:
                    self._next_match()
                self._unread=self._looked=0
                self._opening=None
                self.reader.round_seen=None
                return {"status":"Advisor: match ended; waiting for the next match","action":None,"clear":True}
            return {"status":"Match ended; no automatic requeue", "stop":True}
        stake="confirmthestake" in norm
        if self.phase=="board":
            if stake:
                if self.advisor and not self.execute:
                    lead=self._last_round_lead(image)
                    if lead is not None:
                        return lead
                    status="Advisor: stake panel open; waiting for next round"
                    if self.state is not None and (getattr(self.reader,"round_seen",None) or 0)>self.state.round:
                        return {**self._unreadable("the round before this panel was not read"),"status":status}
                    return self._with_advice({"status":status,"action":None})
                raise RecognitionError("Unexpected open stake panel; close it before starting")
            if self.advisor and not self.execute:
                # The Advisor never clicks, so a frame caught mid-animation is
                # skipped rather than ending the run; Auto-Play still stops.
                self.reader.round_now=None
                try:
                    board=self.reader.board(image,self.state,self.submitted,allow_mid_match=True)
                except RecognitionError as error:
                    self.board_candidate=None
                    self._note_round3_hud(image)
                    return self._unreadable(error)
            else:
                board=self.reader.board(image,self.state,self.submitted)
            if board is None:
                self.board_candidate=None
                self._note_round3_hud(image)
                res={"status":"Waiting for a readable YOUR TURN board", "action":None}
                if self.advisor and not self.execute and getattr(self.reader,"round_now",None) is not None:
                    unread=self._unreadable("cards still moving")
                    res.update({k:unread[k] for k in ("warning","clear") if k in unread})
                return res
            if self.awaiting_round==board.state.round:
                return {"status":"Waiting for round submission receipt", "action":None}
            if (self.advisor and not self.execute and self.state is not None
                    and board.state.round<self.state.round):
                # A new match started without its result screen being read.
                self._end_match()
                self._next_match()
            if self.execute:
                # Compare public state, not the ticking timer or animated pixels.
                fingerprint=(board.state,board.observed_card,board.spent)
                now=self.clock()
                settled=(fingerprint==self.board_candidate
                         and self.board_candidate_at is not None
                         and 0 <= now-self.board_candidate_at <= 20)
                self.board_candidate=fingerprint
                self.board_candidate_at=now
                if not settled:
                    return {"status":"Waiting for a second matching board reading", "action":None}
                self.board_candidate=None
            elif self.advisor and self._bet_just_placed(board):
                return self._with_advice({"status":"Advisor: bet placed; waiting for the round","action":None})
            elif self.advisor:
                board=self._catch_up(image,board)
            if (self.recorder is not None and self.state is not None
                    and board.state.round==self.state.round+1
                    and not (board.state.round==4
                             and getattr(self,"_round3_recorded",None)==self.session_id)
                    # Once: a frame that fails after this (see step) puts the
                    # earlier board back, and the next frame reads this round
                    # again (live 17 Dec 2026: one round written three times).
                    and getattr(self,"_recorded",None)!=(self.session_id,self.state.round)):
                if self.recorder.round(self.session_id,self.mode,self.state,board.state,board.spent,
                                       **self._worked_out(board)) is not None:
                    self._recorded=(self.session_id,self.state.round)
            self.state=board.state
            self.observed=board.observed_card
            self._mode_from_life(board.state)
            if not self.execute:
                if self.advisor:
                    rec = recommend_move(self.state, side=0, observed_card=board.observed_card, mode=self.mode)
                    self._last_recommendation = self._advised(rec,self.state,board.observed_card)
                    self._unread=0
                    # Its round may have been guessed, with "ROUND n" hidden.
                    self.reader.round_seen=self.state.round
                    return {"status":f"Advisor: {rec.reason}", "round":self.state.round,
                            "cards":[[c.name for c in p.hand] for p in self.state.players],
                            "board":board_summary(self.state,board.observed_card),
                            "recommendation":self._last_recommendation, "action":None}
                return {"status":"Inspect: board recognized", "round":self.state.round,
                        "cards":[[c.name for c in p.hand] for p in self.state.players],"action":None}
            rec = recommend_move(self.state, side=0, observed_card=board.observed_card, mode=self.mode)
            self.pending = Move(rec.card_index, rec.pillz, rec.fury)
            self._last_recommendation = {**rec.to_dict(),"board":board_summary(self.state,board.observed_card)}
            selected=self.state.players[0].hand[self.pending.card]
            effects=selected.ability
            if sum(c.clan==selected.clan for c in self.state.players[0].hand)>=2:
                effects+=selected.bonus
            def _cond_active(cond):
                if "+" in cond:
                    return all(_cond_active(part) for part in cond.split("+"))
                if cond=="always": return True
                if cond=="courage": return self.state.leader==0
                if cond=="reprisal": return self.state.leader==1
                if cond=="confidence": return self.state.players[0].last_won is True
                if cond=="revenge": return self.state.players[0].last_won is False
                if cond=="day": return self.state.day is True
                if cond=="night": return self.state.day is False
                return False
            def _plain(e,name):
                # Gated, both-sides or scaled effects are not predicted here; a
                # resulting panel mismatch stops execution instead of guessing.
                return (e.stat==name and not e.opponent and not e.both and not e.gates
                        and e.multiplier=="none" and _cond_active(e.condition))
            own_power=[e for e in effects if _plain(e,"power")]
            own_attack=[e for e in effects if _plain(e,"attack")]
            own_damage=[e for e in effects if _plain(e,"damage")]
            self.panel_power=max(1,selected.power+sum(e.amount for e in own_power))
            self.panel_attack_bonus=sum(e.amount for e in own_attack)
            self.panel_damage=max(1,selected.damage+sum(e.amount for e in own_damage))
            self.expected_damage=self.panel_damage
            self.fury_on=False
            self._min_attempts=0
            self._fury_attempts=0
            self.phase="selected"
            self._panel_wait=0
            self._panel_seen=False
            return self.action(*self.hand_point(self.pending.card),
                               f"Round {self.state.round}: select {self.state.players[0].hand[self.pending.card].name}")
        if not stake:
            if isinstance(self.reader,CanvasReader) and self.state is not None:
                if self.reader.round_scene(image):
                    cached=getattr(self.reader,"_last_banner",None)
                    btxt=cached[1] if cached else ""
                    m=re.search(r"ROUND\s*(\d)\s*[/|]\s*4",btxt,re.I)
                    if m and int(m[1])>self.state.round:
                        # Round already advanced (e.g. manual confirm or fast resolve);
                        # resume seamlessly on the new round instead of stopping.
                        self.submitted=self.pending
                        self.phase="board"
                        self.panel_candidate=None
                        self._panel_wait=0
                        self._panel_seen=False
                        return {"status":f"Round {int(m[1])} started; reading board", "action":None}
            if self.phase=="selected" and getattr(self,"_panel_wait",0)<5:
                self._panel_wait=getattr(self,"_panel_wait",0)+1
                return {"status":"Waiting for stake panel or next round", "action":None}
            # Animation after confirm is expected, otherwise no blind clicks.
            raise RecognitionError("Stake panel disappeared before a verified submission")
        self._panel_wait=0
        self._panel_seen=True
        selected=self.reader.text(image,(.32,.20,.47,.27),.8)
        expected=self.state.players[0].hand[self.pending.card].name
        name_ok=(normalize(selected)==normalize(expected))
        if not name_ok and getattr(getattr(self.reader,"catalog",None),"star_catalog",None) is not None and selected.strip():
            resolved=self.reader.catalog.star_catalog.resolve(selected)
            name_ok=(resolved is not None and resolved.norm_name==normalize(expected))
        if not name_ok:
            raise RecognitionError(f"Selected card differs from {expected}: {selected!r}")
        panel_number=getattr(self.reader,"panel_number",None)
        attack=(panel_number(image,CanvasReader.PANEL_ATTACK,"attack") if panel_number
                else self.reader.number(image,CanvasReader.PANEL_ATTACK))
        damage=(panel_number(image,CanvasReader.PANEL_DAMAGE,"damage") if panel_number
                else self.reader.number(image,CanvasReader.PANEL_DAMAGE))
        fingerprint=(self.phase,normalize(selected),attack,damage)
        now=self.clock()
        settled=(fingerprint==self.panel_candidate and self.panel_candidate_at is not None
                 and 0 <= now-self.panel_candidate_at <= 20)
        self.panel_candidate=fingerprint
        self.panel_candidate_at=now
        if not settled:
            return {"status":"Waiting for a second matching stake-panel reading", "action":None}
        targets=self.stake_targets(image)
        src=targets["_source"]
        def at(key,status):
            x,y=targets[key]
            return self.action(x,y,f"{status} [{key.upper()} via {src[key]}]")
        if self.phase=="fury" and damage==self.panel_damage and self._fury_attempts<2:
            # The Fury toggle did not register (damage unchanged): retry once.
            self._fury_attempts+=1
            return at("fury","Fury did not register; retry once")
        if self.phase=="selected" and damage!=self.expected_damage and isinstance(damage,int):
            # The panel is the truth for this card's damage before any Fury; some
            # conditions (After/Versus/chains) can't be judged from the board.
            self.panel_damage=self.expected_damage=damage
        if damage!=self.expected_damage:
            raise RecognitionError(
                f"Damage panel shows {damage}, expected {self.expected_damage} "
                f"({'with' if self.fury_on else 'no'} Fury)")
        if self.phase=="selected":
            self.phase="reset"
            self._min_attempts=1
            return at("min","Reset paid pillz to zero")
        all_in=False
        if self.phase=="reset":
            atk_bonus=getattr(self,"panel_attack_bonus",0)
            self.base_attack=self.panel_power
            if attack!=self.panel_power+atk_bonus:
                if self._min_attempts<2:
                    self._min_attempts+=1
                    return at("min","MIN did not reach zero paid pillz; retry once")
                raise RecognitionError("MIN did not confirm zero paid pillz at the expected power")
            # A fresh panel defaults Fury off; never reuse a manually edited panel.
            self.remaining=self.pending.pillz
            self.expected_attack=attack
            if self.pending.fury:
                if "fury" in targets:
                    self.phase="fury"
                    self.fury_on=True
                    self.expected_damage=self.panel_damage+2
                    self._fury_attempts=1
                    return at("fury","Turn on Fury; verify +2 damage")
                # No Fury button found on screen or in calibration: keep the
                # same paid pillz and submit honestly without Fury.
                self.pending=Move(self.pending.card,self.pending.pillz,False)
            self.phase="increment"
            all_in=True
        elif self.phase=="fury":
            if attack!=self.expected_attack:
                raise RecognitionError("Fury changed the displayed attack unexpectedly")
            self.phase="increment"
        elif self.phase=="increment" and attack!=self.expected_attack:
            raise RecognitionError("Displayed attack does not confirm the last pillz increment")
        if (all_in and not self.fury_on and self.remaining
                and self.remaining==self.state.players[0].pillz):
            # MAX is only used for an exact all-in allocation, after verified
            # MIN/no-Fury. Its resulting attack must still settle and match.
            atk_bonus=getattr(self,"panel_attack_bonus",0)
            self.expected_attack=self.base_attack*(self.remaining+1)+atk_bonus
            self.remaining=0
            return at("max","Allocate all remaining paid pillz with MAX; verify attack")
        if self.remaining:
            self.remaining-=1
            self.expected_attack+=self.base_attack
            return at("plus","Add one paid pill; verify attack on the next frame")
        # Mark attempted BEFORE the external click. Never retry confirmation.
        self.submitted=self.pending
        self.awaiting_round=self.state.round
        self.phase="board"
        fury_text="with Fury" if self.pending.fury else "no Fury"
        return at("confirm",f"Confirm {self.pending.pillz} paid pillz, {fury_text}")
