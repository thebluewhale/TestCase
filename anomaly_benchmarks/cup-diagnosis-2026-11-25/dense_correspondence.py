import json
from pathlib import Path
import cv2
import numpy as np
from PIL import Image
from review_anomaly_v3.observations.object_context import pixel_bounds
p=Path('work/object-cup-diagnosis-2026-11-25/analysis.json');d=json.loads(p.read_text());frames=[np.asarray(Image.open(p.parent/f'frame-{i}.png').convert('L').resize((640,360),Image.Resampling.BILINEAR)) for i in range(150,154)];seq=[]
for name,index,box in [('old_cup',0,d['track']['observations'][0]['bbox_xywh']),('new_package',3,d['track']['observations'][1]['bbox_xywh'])]:
 l,t,r,b=pixel_bounds(box,(1280,720),frames[index].shape);tpl=frames[index][t:b,l:r];hh,ww=tpl.shape;rows=[]
 for i,frame in enumerate(frames):
  scores=cv2.matchTemplate(frame,tpl,cv2.TM_CCOEFF_NORMED);_,score,_,(x,y)=cv2.minMaxLoc(scores);scores[max(0,y-hh//2):y+hh//2+1,max(0,x-ww//2):x+ww//2+1]=-1;competitor=float(scores.max())
  rows.append({'time_sec':(150+i)/30,'ncc':score,'competitor':competitor,'margin':score-competitor,'bbox_xywh':[2*x,2*y,2*ww,2*hh]})
 seq.append({'appearance':name,'frames':rows})
d['dense_appearance_diagnostics']=seq;p.write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n');print(json.dumps(seq,indent=2))
