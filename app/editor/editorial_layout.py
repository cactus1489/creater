"""Validated opt-in ASS composition helpers; no renderer or source-image writer."""
import copy
import math
import re
import unicodedata
from dataclasses import asdict


def fail():raise ValueError('LAYOUT_EDITORIAL_INVALID')
def number(v):return type(v) in (int,float) and math.isfinite(v)
def text(v,limit=200):
    if (not isinstance(v,str) or not 1<=len(v.strip())<=limit
            or any(ord(c)<32 for c in v) or any(c in v for c in '{}\\')):fail()
def color(v):
    if not isinstance(v,str) or re.fullmatch('[0-9A-Fa-f]{6}',v) is None:fail()
def normalized(s):return re.sub(r'\s+','',s)
def width(text,size):
    return sum(0.35 if c.isspace() else 1 if unicodedata.east_asian_width(c) in 'WF' else .55 for c in text)*size


def validate(value,layout):
    from app.editor.layout import Rect
    required={'version','background','ink','caption_background','upscale_images','font_scale_percent',
              'hook_lines','caption_lines','support_area','support_font_size','supports','cover'}
    if not isinstance(value,dict) or set(value)-required-{'accent'} or required-set(value):fail()
    if type(value['version']) is not int or value['version']!=1 or type(value['upscale_images']) is not bool:fail()
    for k in ('background','ink','caption_background'):color(value[k])
    if type(value['font_scale_percent']) is not int or not 100<=value['font_scale_percent']<=140:fail()
    if layout.scene_overrides:fail()
    def lines(rows,area):
        if not isinstance(rows,list) or not 1<=len(rows)<=area.max_lines:fail()
        for row in rows:
            text(row)
            if width(row,area.font_size)>area.rect.width-24:fail()
        # Actual raster fit is checked by native integration; clip is defense in depth.
        if len(rows)*area.font_size*1.33>area.rect.height-16:fail()
    lines(value['hook_lines'],layout.title)
    if not isinstance(value['caption_lines'],list) or len(value['caption_lines'])!=5:fail()
    for row in value['caption_lines']:lines(row,layout.caption)
    try:area=Rect(**value['support_area'])
    except (TypeError,ValueError):fail()
    if (not layout.safe_rect.contains(area) or area.overlaps(layout.title.rect)
            or area.overlaps(layout.image) or area.overlaps(layout.caption.rect)):fail()
    if type(value['support_font_size']) is not int or not 24<=value['support_font_size']<=48:fail()
    if not isinstance(value['supports'],list) or len(value['supports'])>4:fail()
    seen=set()
    for row in value['supports']:
        if not isinstance(row,dict) or set(row)!={'scene_id','text'} or type(row['scene_id']) is not int or row['scene_id'] not in range(2,6) or row['scene_id'] in seen:fail()
        text(row['text']);seen.add(row['scene_id'])
        if width(row['text'],value['support_font_size'])>area.width-24:fail()
    if 'accent' in value:
        accent=value['accent']
        if not isinstance(accent,dict) or set(accent)!={'x','y','width','height','color'}:fail()
        color(accent['color'])
        try:r=Rect(**{k:v for k,v in accent.items() if k!='color'})
        except (TypeError,ValueError):fail()
        if not layout.safe_rect.contains(r):fail()
    c=value['cover']
    keys={'scene_id','source_width','source_height','center_x','center_y','width','height','rotation_degrees','background','ink','font_size','text'}
    if not isinstance(c,dict) or set(c)!=keys:fail()
    if type(c['scene_id']) is not int or c['scene_id']!=3:fail()
    for k in ('source_width','source_height'):
        if type(c[k]) is not int or not 128<=c[k]<=4096:fail()
    for k in ('center_x','center_y','width','height','rotation_degrees'):
        if not number(c[k]):fail()
    if not 0<c['width']<=c['source_width']*.6 or not 0<c['height']<=c['source_height']*.2 or abs(c['rotation_degrees'])>35:fail()
    for k in ('background','ink'):color(c[k])
    text(c['text'],40)
    if type(c['font_size']) is not int or not 16<=c['font_size']<=40:fail()
    angle=math.radians(c['rotation_degrees'])
    for x in (-c['width']/2,c['width']/2):
        for y in (-c['height']/2,c['height']/2):
            px=c['center_x']+x*math.cos(angle)+y*math.sin(angle)
            py=c['center_y']-x*math.sin(angle)+y*math.cos(angle)
            if not 0<=px<=c['source_width'] or not 0<=py<=c['source_height']:fail()
    return copy.deepcopy(value)


def check_plan(plan,layout):
    e=layout.editorial
    if normalized(''.join(e['hook_lines']))!=normalized(plan['hook']):raise ValueError('LAYOUT_EDITORIAL_TEXT_CHANGED')
    for scene,lines in zip(plan['scenes'],e['caption_lines']):
        if normalized(''.join(lines))!=normalized(scene['subtitle']):raise ValueError('LAYOUT_EDITORIAL_TEXT_CHANGED')


def image_geometry(layout,source_width,source_height,scene_id):
    box=layout.image_for(scene_id);scale=min(box.width/source_width,box.height/source_height)
    if not layout.editorial['upscale_images']:scale=min(1,scale)
    w=max(2,math.floor(source_width*scale/2)*2);h=max(2,math.floor(source_height*scale/2)*2)
    return {'x':box.x+(box.width-w)/2,'y':box.y+(box.height-h)/2,'width':w,'height':h}


def cover_geometry(layout):
    c=layout.editorial['cover'];image=image_geometry(layout,c['source_width'],c['source_height'],3)
    sx=image['width']/c['source_width'];sy=image['height']/c['source_height']
    return {'scene_id':3,'center_x':image['x']+c['center_x']*sx,'center_y':image['y']+c['center_y']*sy,
            'width':c['width']*sx,'height':c['height']*sy,'rotation_degrees':c['rotation_degrees'],
            'source_region':copy.deepcopy(c),'image_geometry':image,'source_modified':False,'opacity':1.0}


def validate_media(layout,media,effects):
    if layout is None or layout.editorial is None:return
    import struct
    from pathlib import Path
    item=next((row for row in media if row['scene_id']==3),None)
    if item is None or item['type']!='image':raise ValueError('LAYOUT_COVER_IMAGE_MISMATCH')
    raw=Path(item['path']).read_bytes()
    c=layout.editorial['cover']
    if raw[:8]!=b'\x89PNG\r\n\x1a\n' or len(raw)<24 or struct.unpack('>II',raw[16:24])!=(c['source_width'],c['source_height']):
        raise ValueError('LAYOUT_COVER_IMAGE_MISMATCH')
    if effects is not None and effects['settings']['scenes'][2]['animation']['type']!='static':
        raise ValueError('LAYOUT_COVER_REQUIRES_STATIC_SCENE')


def ass_color(rgb):return rgb[4:6]+rgb[2:4]+rgb[0:2]
def rounded(w,h,r):
    # ASS drawing coordinates, rounded paper/card corners.
    return f'm {r:g} 0 l {w-r:g} 0 b {w:g} 0 {w:g} 0 {w:g} {r:g} l {w:g} {h-r:g} b {w:g} {h:g} {w:g} {h:g} {w-r:g} {h:g} l {r:g} {h:g} b 0 {h:g} 0 {h:g} 0 {h-r:g} l 0 {r:g} b 0 0 0 0 {r:g} 0'


def build_ass(plan,layout):
    from app.editor.script_reel import _ass_time
    from app.editor.layout import escape_text
    check_plan(plan,layout);e=layout.editorial
    header=('[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n'
            'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n')
    for name in ('Hook','Subtitle','Support','Panel','CoverPanel','CoverText','Accent'):
        header+=f'Style: {name},Malgun Gothic,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n'
    header+='\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    events=[]
    def event(layer,start,end,style,tags,body):events.append(f'Dialogue: {layer},{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,{{{tags}}}{body}')
    def clip(box):return f'\\clip({box.x},{box.y},{box.right},{box.bottom})'
    def label(style,start,end,lines,box,size,rgb,rotation=0,center=None,bold=1):
        x,y=center or (box.x+box.width/2,box.y+box.height/2)
        tags=(f'\\an5\\pos({x:.3f},{y:.3f})\\org({x:.3f},{y:.3f})\\fs{size}\\fscx{e["font_scale_percent"]}\\fscy{e["font_scale_percent"]}'
              f'\\frz{rotation:g}\\bord0\\shad0\\b{bold}\\alpha&H00&\\1c&H{ass_color(rgb)}&'+clip(box))
        event(5,start,end,style,tags,r'\N'.join(escape_text(s) for s in lines))
    def panel(style,start,end,box,rgb,radius=28,center=None,rotation=0):
        x,y=center or (box.x+box.width/2,box.y+box.height/2)
        tags=f'\\an5\\pos({x:.3f},{y:.3f})\\org({x:.3f},{y:.3f})\\frz{rotation:g}\\fscx100\\fscy100\\alpha&H00&\\1c&H{ass_color(rgb)}&\\bord0\\shad0\\p1'
        event(4,start,end,style,tags,rounded(box.width,box.height,radius))
    from app.editor.layout import Rect
    label('Hook',0,plan['scenes'][0]['end_seconds'],e['hook_lines'],layout.title.rect,layout.title.font_size,e['ink'])
    if 'accent' in e:
        a=e['accent'];panel('Accent',0,plan['scenes'][0]['end_seconds'],Rect(a['x'],a['y'],a['width'],a['height']),a['color'],1)
    area=Rect(**e['support_area'])
    for scene,lines in zip(plan['scenes'],e['caption_lines']):
        start,end=scene['start_seconds'],scene['end_seconds'];panel('Panel',start,end,layout.caption.rect,e['caption_background'])
        label('Subtitle',start,end,lines,layout.caption.rect,layout.caption.font_size,'FFFFFF')
        for support in e['supports']:
            if support['scene_id']==scene['id']:label('Support',start,end,[support['text']],area,e['support_font_size'],'4D6055')
        if scene['id']==3:
            c=e['cover'];geo=cover_geometry(layout);center=(geo['center_x'],geo['center_y'])
            box=Rect(0,0,round(geo['width']),round(geo['height']))
            panel('CoverPanel',start,end,box,c['background'],6,center,c['rotation_degrees'])
            label('CoverText',start,end,[c['text']],layout.image,c['font_size'],c['ink'],c['rotation_degrees'],center,0)
    return header+'\n'.join(events)+'\n'


def manifest(plan,layout):
    check_plan(plan,layout);e=layout.editorial
    return {'version':1,'settings':layout.to_dict(),'safe_rect':asdict(layout.safe_rect),
            'source':'approved_local_A_plus_B_preview_not_instagram_specification','text_fit':'approved_whole_word_lines_with_safe_clip',
            'hook':{'text':plan['hook'],'start_seconds':0,'end_seconds':plan['scenes'][0]['end_seconds'],'lines':e['hook_lines'],'font_size':layout.title.font_size},
            'captions':[{'scene_id':s['id'],'text':s['subtitle'],'start_seconds':s['start_seconds'],'end_seconds':s['end_seconds'],'lines':lines,'font_size':layout.caption.font_size} for s,lines in zip(plan['scenes'],e['caption_lines'])],
            'editorial':{'cover':cover_geometry(layout),'original_image_modified':False,'background':e['background'],'caption_panel':asdict(layout.caption.rect)}}
