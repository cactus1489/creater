"""Adjustable local Reels layout, separate from audio and scene schemas.

These are conservative presentation defaults, not an Instagram specification.
No layout binding means the existing legacy renderer remains in use.
"""
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re

from app.editor.local_reel import PROJECT_ROOT

TEXT_PADDING = 12
LINE_HEIGHT_EM = 1.7

@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def __post_init__(self):
        if (any(type(v) is not int for v in (self.x,self.y,self.width,self.height))
                or min(self.x,self.y)<0 or min(self.width,self.height)<=0):
            raise ValueError("LAYOUT_RECT_INVALID")

    @property
    def right(self): return self.x+self.width

    @property
    def bottom(self): return self.y+self.height

    def contains(self, other):
        return self.x<=other.x and self.y<=other.y and self.right>=other.right and self.bottom>=other.bottom

    def overlaps(self, other):
        return self.x<other.right and other.x<self.right and self.y<other.bottom and other.y<self.bottom


@dataclass(frozen=True)
class TextArea:
    rect: Rect
    font_size: int
    min_font_size: int
    max_lines: int

    def __post_init__(self):
        if (not isinstance(self.rect,Rect) or any(type(v) is not int for v in (self.font_size,self.min_font_size,self.max_lines))
                or not 16<=self.min_font_size<=self.font_size<=96 or not 1<=self.max_lines<=6
                or min(self.rect.width,self.rect.height)<self.min_font_size+2*TEXT_PADDING):
            raise ValueError("LAYOUT_TEXT_AREA_INVALID")


@dataclass(frozen=True)
class ScenePresentation:
    scene_id: int
    image: Rect | None = None
    support_text: str | None = None

    def __post_init__(self):
        # Scene 1 owns the hook area; never cover it with a support message.
        if (type(self.scene_id) is not int or self.scene_id not in range(2,6)
                or self.image is not None and not isinstance(self.image,Rect)
                or self.image is None and self.support_text is None
                or self.support_text is not None and (not isinstance(self.support_text,str)
                    or not 1 <= len(self.support_text.strip()) <= 200)):
            raise ValueError('LAYOUT_SCENE_INVALID')


@dataclass(frozen=True)
class ReelLayout:
    version: int = 1
    width: int = 1080
    height: int = 1920
    top_ui: int = 180
    bottom_ui: int = 340
    left_margin: int = 64
    right_margin: int = 48
    right_ui: int = 150
    title: TextArea = field(default_factory=lambda:TextArea(Rect(64,220,818,240),60,32,3))
    image: Rect = field(default_factory=lambda:Rect(64,500,818,760))
    caption: TextArea = field(default_factory=lambda:TextArea(Rect(64,1300,818,240),48,32,3))
    scene_overrides: tuple = ()
    editorial: dict | None = None

    def __post_init__(self):
        values=(self.version,self.width,self.height,self.top_ui,self.bottom_ui,self.left_margin,self.right_margin,self.right_ui)
        if any(type(v) is not int for v in values) or (self.version,self.width,self.height)!=(1,1080,1920) or min(values)<0:
            raise ValueError("LAYOUT_SETTINGS_INVALID")
        if not isinstance(self.title,TextArea) or not isinstance(self.caption,TextArea) or not isinstance(self.image,Rect):
            raise ValueError("LAYOUT_SETTINGS_INVALID")
        safe=self.safe_rect
        boxes=(self.title.rect,self.image,self.caption.rect)
        if not all(safe.contains(box) for box in boxes) or any(a.overlaps(b) for a,b in
                ((boxes[0],boxes[1]),(boxes[1],boxes[2]),(boxes[0],boxes[2]))):
            raise ValueError("LAYOUT_OVERLAP_OR_UNSAFE")
        if (not isinstance(self.scene_overrides,tuple) or len(self.scene_overrides)>4
                or any(not isinstance(row,ScenePresentation) for row in self.scene_overrides)
                or len({row.scene_id for row in self.scene_overrides})!=len(self.scene_overrides)):
            raise ValueError('LAYOUT_SCENE_INVALID')
        for row in self.scene_overrides:
            if row.image is not None and not self.image.contains(row.image):
                raise ValueError('LAYOUT_SCENE_UNSAFE')
            if row.support_text is not None:fit_text(row.support_text,self.title)
        if self.editorial is not None:
            from app.editor.editorial_layout import validate
            object.__setattr__(self,'editorial',validate(self.editorial,self))

    @property
    def safe_rect(self):
        return Rect(self.left_margin,self.top_ui,self.width-self.left_margin-self.right_margin-self.right_ui,
                    self.height-self.top_ui-self.bottom_ui)

    def to_dict(self):
        result=asdict(self)
        result.pop('scene_overrides')
        result.pop('editorial')
        if self.editorial is not None:result['editorial']=asdict(self)['editorial']
        if self.scene_overrides:
            result['scene_overrides']=[{'scene_id':row.scene_id,
                **({'image':asdict(row.image)} if row.image is not None else {}),
                **({'support_text':row.support_text} if row.support_text is not None else {})}
                for row in self.scene_overrides]
        return result

    def image_for(self,scene_id=None):
        return next((row.image for row in self.scene_overrides
                     if row.scene_id==scene_id and row.image is not None),self.image)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value,dict) or set(value)-set(cls.__dataclass_fields__):
            raise ValueError("LAYOUT_SETTINGS_INVALID")
        values=dict(value)
        try:
            if 'scene_overrides' in values:
                rows=values['scene_overrides']
                if not isinstance(rows,list) or len(rows)>4:raise ValueError('LAYOUT_SCENE_INVALID')
                converted=[]
                for row in rows:
                    if not isinstance(row,dict) or set(row)-{'scene_id','image','support_text'}:
                        raise ValueError('LAYOUT_SCENE_INVALID')
                    entry=dict(row)
                    if 'image' in entry:entry['image']=Rect(**entry['image'])
                    converted.append(ScenePresentation(**entry))
                values['scene_overrides']=tuple(converted)
            for key in ("title","caption"):
                if key in values:
                    row=values[key]
                    if not isinstance(row,dict) or set(row)!={"rect","font_size","min_font_size","max_lines"}:
                        raise ValueError("LAYOUT_SETTINGS_INVALID")
                    values[key]=TextArea(Rect(**row["rect"]),row["font_size"],row["min_font_size"],row["max_lines"])
            if "image" in values: values["image"]=Rect(**values["image"])
            return cls(**values)
        except (TypeError,KeyError):
            raise ValueError("LAYOUT_SETTINGS_INVALID") from None


def escape_text(text):
    return text.replace("\\","＼").replace("{","｛").replace("}","｝")


def fit_text(text, area):
    """Preserve every character; wrap/shrink, then fail instead of truncating.

    One em per code point and 1.7 em per line deliberately overestimate the
    bundled Malgun Gothic Korean/Latin text. This is not phoneme alignment or
    universal glyph measurement. ASS clipping supplies an additional boundary.
    """
    if not isinstance(text,str) or not text.strip() or any(ord(c)<32 and c not in "\n\r\t" for c in text):
        raise ValueError("LAYOUT_TEXT_INVALID")
    text=escape_text(text).replace("\r\n","\n").replace("\r","\n").replace("\t","    ")
    width,height=area.rect.width-2*TEXT_PADDING,area.rect.height-2*TEXT_PADDING
    for size in range(area.font_size,area.min_font_size-1,-1):
        limit=width//size
        if limit<1: continue
        lines=[]
        for paragraph in text.split("\n"):
            while len(paragraph)>limit:
                cut=paragraph.rfind(" ",0,limit)
                cut=cut+1 if cut>0 else limit
                lines.append(paragraph[:cut]); paragraph=paragraph[cut:]
            lines.append(paragraph)
        line_height=math.ceil(size*LINE_HEIGHT_EM)
        if len(lines)<=area.max_lines and line_height*len(lines)<=height:
            return {"lines":lines,"font_size":size,"width":max(map(len,lines))*size,
                    "height":line_height*len(lines),"line_height":line_height}
    raise ValueError("LAYOUT_TEXT_OVERFLOW")


def _style(name,area):
    return (f"Style: {name},Malgun Gothic,{area.font_size},&H00FFFFFF,&H00FFFFFF,&H00101824,&H80000000,"
            "-1,0,0,0,100,100,0,0,1,3,1,8,0,0,0,1")


def _event(layer,start,end,style,text,area):
    from app.editor.script_reel import _ass_time
    fit=fit_text(text,area); box=area.rect
    position=f"{{\\an8\\pos({box.x+box.width/2:g},{box.y+TEXT_PADDING})\\fs{fit['font_size']}\\clip({box.x},{box.y},{box.right},{box.bottom})}}"
    return f"Dialogue: {layer},{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,"+position+r"\N".join(fit["lines"])


def build_layout_ass(plan,layout):
    if layout.editorial is not None:
        from app.editor.editorial_layout import build_ass
        return build_ass(plan,layout)
    header=("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n")
    header+=_style("Hook",layout.title)+"\n"+_style("Subtitle",layout.caption)+"\n\n[Events]\n"
    if any(row.support_text is not None for row in layout.scene_overrides):
        header=header.replace('\n\n[Events]', '\n'+_style('Support',layout.title)+'\n\n[Events]')
    header+="Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    events=[_event(2,0,plan["scenes"][0]["end_seconds"],"Hook",plan["hook"],layout.title)]
    for scene in plan["scenes"]:
        events.append(_event(1,scene["start_seconds"],scene["end_seconds"],"Subtitle",scene["subtitle"],layout.caption))
        for row in layout.scene_overrides:
            if row.scene_id==scene['id'] and row.support_text is not None:
                events.append(_event(2,scene['start_seconds'],scene['end_seconds'],'Support',row.support_text,layout.title))
    return header+"\n".join(events)+"\n"


def media_filter(layout,*,scene_id=None):
    box=layout.image_for(scene_id)
    if layout.editorial is not None:
        scale=f'scale=w={box.width}:h={box.height}' if layout.editorial['upscale_images'] else f"scale=w='min(iw,{box.width})':h='min(ih,{box.height})'"
        return (scale+':force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,'
                f"pad={layout.width}:{layout.height}:{box.x}+({box.width}-iw)/2:{box.y}+({box.height}-ih)/2:color=0x{layout.editorial['background']},"
                'setsar=1,fps=30,setpts=PTS-STARTPTS')
    return (f"scale=w='min(iw,{box.width})':h='min(ih,{box.height})':force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,"
            f"pad={layout.width}:{layout.height}:{box.x}+({box.width}-iw)/2:{box.y}+({box.height}-ih)/2:color=0x1c2738,"
            "setsar=1,fps=30,setpts=PTS-STARTPTS")


def layout_manifest(plan,layout):
    if layout.editorial is not None:
        from app.editor.editorial_layout import manifest
        return manifest(plan,layout)
    return {"version":1,"settings":layout.to_dict(),"safe_rect":asdict(layout.safe_rect),
            "source":"adjustable_local_defaults_not_instagram_specification",
            "text_fit":"conservative_em_envelope_with_ass_clip",
            "hook":{"text":plan["hook"],"start_seconds":0,"end_seconds":plan["scenes"][0]["end_seconds"],
                    **fit_text(plan["hook"],layout.title)},
            "captions":[{"scene_id":s["id"],"text":s["subtitle"],"start_seconds":s["start_seconds"],
                         "end_seconds":s["end_seconds"],**fit_text(s["subtitle"],layout.caption)} for s in plan["scenes"]],
            "media_filter":media_filter(layout),
            **({'scene_presentations':[{'scene_id':row.scene_id,'image':asdict(layout.image_for(row.scene_id)),
                 **({'support':{'text':row.support_text,**fit_text(row.support_text,layout.title)}}
                    if row.support_text is not None else {})} for row in layout.scene_overrides]}
               if layout.scene_overrides else {})}


def _path(value):
    from app.editor.audio import _local_path
    path=_local_path(str(value),Path.cwd())
    if path.suffix.lower()!=".json": raise ValueError("LAYOUT_CONFIG_INVALID")
    return path


def _read(path):
    def pairs(items):
        result={}
        for key,value in items:
            if key in result: raise ValueError("LAYOUT_CONFIG_INVALID")
            result[key]=value
        return result
    return json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=pairs)


def validate_layout_binding(binding):
    if (not isinstance(binding,dict) or set(binding)!={"config_path","config_sha256","settings"}
            or not isinstance(binding["config_path"],str) or not isinstance(binding["config_sha256"],str)
            or re.fullmatch(r"[a-f0-9]{64}",binding["config_sha256"]) is None):
        raise ValueError("PIPELINE_LAYOUT_BINDING_INVALID")
    path=_path(PROJECT_ROOT/binding["config_path"])
    if path.relative_to(PROJECT_ROOT).as_posix()!=binding["config_path"]:
        raise ValueError("PIPELINE_LAYOUT_BINDING_INVALID")
    if ReelLayout.from_dict(binding["settings"]).to_dict()!=binding["settings"]:
        raise ValueError("PIPELINE_LAYOUT_BINDING_INVALID")


def capture_layout(path,*,expected=None):
    from app.pipeline.models import Blocked
    path=_path(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    if expected is not None:
        validate_layout_binding(expected)
        if (expected["config_path"]!=path.relative_to(PROJECT_ROOT).as_posix() or expected["config_sha256"]!=digest):
            raise Blocked("PIPELINE_LAYOUT_INPUT_CHANGED")
    settings=ReelLayout.from_dict(_read(path))
    if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
        raise Blocked("PIPELINE_LAYOUT_INPUT_CHANGED")
    binding={"config_path":path.relative_to(PROJECT_ROOT).as_posix(),"config_sha256":digest,"settings":settings.to_dict()}
    if expected is not None and expected!=binding: raise Blocked("PIPELINE_LAYOUT_INPUT_CHANGED")
    return binding


def assert_current_layout(config):
    if "layout" not in config: return
    from app.pipeline.models import Blocked
    try:
        binding=config["layout"]
        capture_layout(PROJECT_ROOT/binding["config_path"],expected=binding)
    except (OSError,ValueError,TypeError,KeyError):
        raise Blocked("PIPELINE_LAYOUT_INPUT_CHANGED") from None


def bound_layout(config):
    return ReelLayout.from_dict(config["layout"]["settings"]) if "layout" in config else None
