import json
import re
import shutil
from pathlib import Path
from review_anomaly_v3.evaluation.object_comparison import detector_fingerprint
from review_anomaly_v3.io import write_json, sha256_file

base=Path('work/object-sequential-2026-11-25');hold=Path('work/object-sequential-holdout-2026-11-25')
meta=Path('benchmarks/reports/object_sequential_refinement_2026-11-25');hmeta=Path('benchmarks/reports/object_sequential_holdout_2026-11-25')
root=Path('/home/jh_marc.kim/TestCase/anomaly_benchmarks');dev=root/'sequential-refinement-2026-11-25';fresh=root/'sequential-holdout-2026-11-25'
read=lambda p:json.loads(p.read_text())
assert detector_fingerprint()==read(base/'freeze.json')['detector_files_sha256']
assert read(base/'stage4-r2/gate.json')['sufficient']
for filename in ['export_results.py','finalize_results.py','export.log','browser.txt']:
 shutil.copy2(base/filename,meta/filename)
for src,name in [('/tmp/check_sequential_holdout_browser.py','check_holdout_browser.py'),('/tmp/check_sequential_development_browser.py','check_development_browser.py'),('/tmp/verify_anomaly_sequential_isolated.py','check_isolation.py')]:
 shutil.copy2(src,meta/name)
shutil.copy2(hold/'browser.txt',hmeta/'browser.txt')
v=read(meta/'verification.json');v.update(browser_verified=True,decoded_holdout_frames=3600,source_frame_overlap=0,video_hash_overlap=0,post_holdout_fingerprint_unchanged=True)
write_json(meta/'verification.json',v)
write_json(hmeta/'verification.json',dict(detector_version='0.25.1',new_vi_requests=20,seed_requests=20,seed_completed=19,seed_failed=1,decoded_frames=3600,reports_validated=20,browser=read(hold/'browser.txt'),detector_frozen=True,post_result_tuning=False))
# 작은 검증 기록과 브라우저 결과를 복사본에도 반영한다.
shutil.copytree(meta,base/'stage4-r2/new'/meta.name,dirs_exist_ok=True)
shutil.copytree(meta,dev/meta.name,dirs_exist_ok=True)
shutil.copytree(hmeta,hold/hmeta.name,dirs_exist_ok=True)
shutil.copytree(hmeta,fresh/hmeta.name,dirs_exist_ok=True)
shutil.copy2(hold/'browser.txt',fresh/'browser.txt')
for workspace,dest,name,other,relative in [(base/'stage4-r2/new',dev,'OBJECT_SEQUENTIAL_REFINEMENT_2026-11-25.md','OBJECT_SEQUENTIAL_HOLDOUT_2026-11-25.md','../sequential-holdout-2026-11-25/'),(hold,fresh,'OBJECT_SEQUENTIAL_HOLDOUT_2026-11-25.md','OBJECT_SEQUENTIAL_REFINEMENT_2026-11-25.md','../sequential-refinement-2026-11-25/')]:
 text=(workspace/name).read_text().replace(']('+other+')',']('+relative+other+')')
 (workspace/name).write_text(text);(dest/name).write_text(text)
files={}
for src,dst in [(base/'stage4-r2/new',dev),(base/'stage4-r2/cup',dev/'regression-cup'),(base/'stage4-r2/legacy',dev/'regression-legacy'),(hold,fresh)]:
 for p in src.rglob('*'):
  if p.is_file():
   target=dst/p.relative_to(src);digest=sha256_file(p);assert sha256_file(target)==digest,str(target)
   files[str(target.relative_to(root))]=digest
manifest=read(root/'copy_manifest.json');manifest.update(files_sha256=files,browser_verified=True,decoded_holdout_frames=3600)
write_json(root/'copy_manifest.json',manifest)
# 파일명 표의 설명과 실제 후보 수를 고정 결과와 대조한다.
for dest,expected in [(dev,8),(fresh,4)]:
 text=(dest/'index.html').read_text();m=re.search(r'<script id="case-data" type="application/json">(.*?)</script>',text,re.S);cases=json.loads(m.group(1))
 assert len(cases)==20 and sum(c['count'] for c in cases)==expected
 for c in cases:
  assert (dest/c['video']).exists()
  if c['pair_video']:assert (dest/c['pair_video']).exists()
  for e in c['candidates']:
   for im in e['images']:assert (dest/im['path']).exists()
 if dest==fresh:
  assert '48×86px' in next(c['observation'] for c in cases if c['id']=='synthetic-book-11-disappear')
  assert '66×128' in next(c['observation'] for c in cases if c['id']=='synthetic-person-10-area')
print(dict(files_verified=len(files),browser_verified=True,holdout_cases=20,development_cases=20,detector_frozen=True))
