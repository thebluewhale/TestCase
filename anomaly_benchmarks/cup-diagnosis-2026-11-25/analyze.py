import json
from pathlib import Path
import av
from PIL import Image, ImageDraw
r=Path('work/object-motion-refinement-2026-11-25')
out=Path('work/object-cup-diagnosis-2026-11-25')
o=json.loads((r/'reports/original-cup-1/object_observations.json').read_text())
t=next(t for t in o['tracks'] if t['track_id']=='annotation-0-track-32')
frames={}
with av.open(str(r/'videos/original-cup-1.mp4')) as c:
 for i,f in enumerate(c.decode(video=0)):
  if 144<=i<=162:frames[i]=f.to_image()
# Original adjacent frames; solid red is actual API observation (only exact timestamps).
ids=[144,147,149,150,151,152,153,154,156,159,162]
sheet=Image.new('RGB',(640*3,390*4),'#eeeeee')
for n,i in enumerate(ids):
 im=frames[i].copy();d=ImageDraw.Draw(im)
 for obs in t['observations']:
  if abs(obs['time_sec']-i/30)<1e-5:
   x,y,w,h=obs['bbox_xywh'];d.rectangle((x,y,x+w,y+h),outline='red',width=6)
 im=im.resize((640,360));x=n%3*640;y=n//3*390;sheet.paste(im,(x,y+30));ImageDraw.Draw(sheet).text((x+8,y+8),f'{i/30:.4f}s (frame {i})',fill='black')
sheet.save(out/'original-cup-sequence.jpg')
for i in [150,151,152,153]:frames[i].save(out/f'frame-{i}.png')
print(out/'original-cup-sequence.jpg')
