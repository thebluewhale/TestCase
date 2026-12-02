import json
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw
from review_anomaly_v3.config import load_config
from review_anomaly_v3.observations.object_context import pixel_bounds
from review_anomaly_v3.io import sha256_file
r=Path('work/object-motion-refinement-2026-11-25');out=Path('work/object-cup-diagnosis-2026-11-25');cfg=load_config().objects
obs=json.loads((r/'reports/original-cup-1/object_observations.json').read_text());tr=next(t for t in obs['tracks'] if t['track_id']=='annotation-0-track-32')
event=json.loads((r/'reports/original-cup-1/object_candidates.json').read_text())['events'][0]
ims=[Image.open(out/f'frame-{i}.png') for i in [150,151,152,153]]
fs=[np.asarray(im.convert('L').resize((640,360),Image.Resampling.BILINEAR)) for im in ims]
# Diagnostic only: fixed-size correspondence; scores are not normal/identity certification.
records=[]
for si,di,box in [(0,3,tr['observations'][0]['bbox_xywh']),(3,0,tr['observations'][1]['bbox_xywh'])]:
 l,t,rr,b=pixel_bounds(box,(1280,720),fs[si].shape);template=fs[si][t:b,l:rr]
 scores=cv2.matchTemplate(fs[di],template,cv2.TM_CCOEFF_NORMED);_,score,_,(x,y)=cv2.minMaxLoc(scores)
 records.append({'source_frame':[150,151,152,153][si],'destination_frame':[150,151,152,153][di],'source_box':box,'best_ncc':score,'best_source_coordinates_xywh':[2*x,2*y,2*template.shape[1],2*template.shape[0]]})
# Find individual tiles responsible for preserving the candidate.
l,t,rr,b=pixel_bounds(event['bbox_xywh'],(1280,720),fs[0].shape)
diff=np.abs(np.diff(np.array([f[t:b,l:rr] for f in fs],dtype=np.float32),axis=0));tiles=[]
for y in range(0,diff.shape[1],16):
 for x in range(0,diff.shape[2],16):
  tile=diff[:,y:y+32,x:x+32]
  if min(tile.shape[1:])<8:continue
  values=tile.mean(axis=(1,2));peak=float(values.max()/max(float(values.sum()),1e-6))
  if values.max()>=cfg.temporal_tile_mae and peak>=cfg.temporal_tile_peak_share:
   tiles.append({'source_box':[2*(l+x),2*(t+y),2*tile.shape[2],2*tile.shape[1]],'step_mae':values.tolist(),'peak_share':peak})
sheet=Image.new('RGB',(1280,790),'#eeeeee')
for j,im in enumerate([ims[0],ims[-1]]):
 im=im.copy();d=ImageDraw.Draw(im)
 for v in tiles:
  x,y,w,h=v['source_box'];d.rectangle((x,y,x+w,y+h),outline='yellow',width=4)
 for rec in records:
  if rec['destination_frame']==[150,153][j]:
   x,y,w,h=rec['best_source_coordinates_xywh'];d.rectangle((x,y,x+w,y+h),outline='lime',width=5)
 box=tr['observations'][j]['bbox_xywh'];x,y,w,h=box;d.rectangle((x,y,x+w,y+h),outline='red',width=5)
 sheet.paste(im.resize((640,360)),(640*j,35));ImageDraw.Draw(sheet).text((640*j+10,10),f'{[5.0,5.1][j]:.1f}s: red=API, green=appearance match, yellow=abrupt tiles',fill='black')
 for k,rec in enumerate(records):
  source=ims[0] if rec['source_frame']==150 else ims[-1];target=ims[0] if rec['destination_frame']==150 else ims[-1]
  for idx,(img,box) in enumerate([(source,rec['source_box']),(target,rec['best_source_coordinates_xywh'])]):
   x,y,w,h=box;crop=img.crop((round(x),round(y),round(x+w),round(y+h)));crop.thumbnail((300,320));sheet.paste(crop,(k*640+idx*310+10,450));ImageDraw.Draw(sheet).text((k*640+idx*310+10,420),f'{"template" if idx==0 else "matched"} frame {rec["source_frame"] if idx==0 else rec["destination_frame"]}',fill='black')
sheet.save(out/'correspondence-and-tiles.jpg')
# Signature audit across fixed 39-video outputs, without changing their predictions.
audit=[]
for run in [r,Path('work/object-motion-regression-2026-11-25')]:
 for p in sorted((run/'reports').glob('*/object_candidates.json')):
  d=json.loads(p.read_text());o=json.loads((p.parent/'object_observations.json').read_text());tracks={t['track_id']:t for t in o['tracks']}
  for e in d['events']:
   if e['status']!='candidate':continue
   trk=tracks[e['track_id']];fr=trk['observations'];firstpair=len(fr)>1 and abs(fr[0]['time_sec']-e['start_sec'])<1e-5 and abs(fr[1]['time_sec']-e['end_sec'])<1e-5
   audit.append({'clip':p.parent.name,'kind':e['kind'],'codes':e['codes'],'track':e['track_id'],'track_confidence':trk['confidence'],'first_pair':firstpair,'start_sec':e['start_sec'],'end_sec':e['end_sec']})
data={'scope':'Analysis only; detector/config/labels/predictions unchanged; no API requests','video_sha256':sha256_file(r/'videos/original-cup-1.mp4'),'source_report_sha256':sha256_file(r/'reports/original-cup-1/report.json'),'event':event,'track':tr,'appearance_diagnostics':records,'abrupt_tiles':tiles,'displayed_candidate_signature_audit':audit}
(out/'analysis.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'appearance':records,'abrupt_tiles':tiles,'audit':audit},ensure_ascii=False,indent=2))
