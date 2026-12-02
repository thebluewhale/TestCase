"""단계별 고정 입력/원시 응답 59개 재생 및 사전 명시 게이트. 원격 호출 없음."""
import argparse,json,shutil,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from review_anomaly_v3.config import load_config,Config
from review_anomaly_v3.evaluation.object_comparison import PROTOCOL,detector_fingerprint,evaluate,validate_plan
from review_anomaly_v3.io import write_json,sha256_file
from review_anomaly_v3.pipeline import inspect_media,validate_artifacts
BASE=Path('work/object-sequential-2026-11-25')
PARENTS={'new':'work/object-new-lineages-2026-11-25','cup':'work/object-switch-refinement-2026-11-25','legacy':'work/object-switch-regression-2026-11-25'}
def protocol(root):
 p=json.loads((root/'plan.json').read_text());PROTOCOL.update(p['protocol']);return validate_plan(root)
def metrics(root):
 s=json.loads((root/'summary.json').read_text());positives=[r for r in s['results'] if r['events']];normals=[r for r in s['results'] if r['stratum']=='controlled_synthetic' and not r['events']];orig=[r for r in s['results'] if r['stratum']=='lasot_original']
 return {'detected':sum(e['detected'] for r in positives for e in r['events']),'typed':sum(e['code_detected'] for r in positives for e in r['events']),'positive_extra':sum(r['unmatched_displayed_candidates'] for r in positives),'control_candidates':sum(r['displayed_candidates'] for r in normals),'original_candidates':sum(r['displayed_candidates'] for r in orig),'not_verifiable_ids':sorted(r['id'] for r in s['results'] if r['coverage']['observability']!='verifiable'),'failed_ids':sorted(r['id'] for r in s['results'] if r['execution'] in ('failed','unrun'))}
p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','run','evaluate']);p.add_argument('--stage',required=True);p.add_argument('--set',choices=list(PARENTS));a=p.parse_args();stage=BASE/a.stage
if a.action=='prepare':
 stage.mkdir(exist_ok=False)
 shutil.copytree('review_anomaly_v3',stage/'source/review_anomaly_v3',ignore=shutil.ignore_patterns('__pycache__'));shutil.copytree('config',stage/'source/config')
 for name in ['pyproject.toml','uv.lock']:shutil.copy2(name,stage/'source'/name)
 for name,parent in PARENTS.items():
  src=Path(parent);root=stage/name;root.mkdir()
  for folder in ['videos','labels','api','seeds']:shutil.copytree(src/folder,root/folder)
  for filename in ['human_review.json']:
   if (src/filename).exists():shutil.copy2(src/filename,root/filename)
  plan=json.loads((src/'plan.json').read_text());assert sha256_file(src/'plan.json')==(src/'plan.sha256').read_text().strip()
  write_json(root/'config.json',load_config().model_dump(mode='json'));plan['config_sha256']=sha256_file(root/'config.json');plan['detector_files_sha256']=detector_fingerprint();plan['parent_comparison_sha256']=sha256_file(src/'plan.json');plan['sequential_stage']=a.stage
  for sample in plan['samples']:sample['api_reused']=True
  write_json(root/'plan.json',plan);(root/'plan.sha256').write_text(sha256_file(root/'plan.json')+'\n');protocol(root)
 print('Prepared',a.stage,flush=True)
elif a.action=='run':
 root=stage/a.set;plan=protocol(root)
 def run(s):
  out=root/'reports'/s['id']
  if not out.exists():inspect_media(root/s['video'],out,Config.model_validate(json.loads((root/'config.json').read_text())),profile='object_temporal',object_api=root/'api'/s['id'],object_seed_api=root/'seeds'/s['id'])
  report=validate_artifacts(out);return {'id':s['id'],'candidates':len(report.findings),'status':report.execution.status}
 with ThreadPoolExecutor(max_workers=2) as pool:
  for row in pool.map(run,plan['samples']):print(json.dumps(row),flush=True)
else:
 current={};baseline={};input_checks={}
 for name,parent in PARENTS.items():
  root=stage/name;protocol(root);evaluate(root);current[name]=metrics(root);baseline[name]=metrics(Path(parent))
  p=json.loads((root/'plan.json').read_text());old=json.loads((Path(parent)/'plan.json').read_text());assert p['protocol']==old['protocol']
  for x,y in zip(p['samples'],old['samples'],strict=True):
   assert x['id']==y['id'] and x['events']==y['events'] and x['video_sha256']==y['video_sha256']
   for rel in [x['video'],f"api/{x['id']}/raw_response.json",f"seeds/{x['id']}/raw_response.json"]:assert sha256_file(root/rel)==sha256_file(Path(parent)/rel)
   if x.get('labels'):assert sha256_file(root/x['labels'])==sha256_file(Path(parent)/y['labels'])
  if (root/'human_review.json').exists():assert sha256_file(root/'human_review.json')==sha256_file(Path(parent)/'human_review.json')
  input_checks[name]=True
 reasons=[]
 n=current['new']
 for key,target in [('detected',8),('typed',8),('control_candidates',0),('positive_extra',0)]:
  if n[key]!=target:reasons.append(f'new.{key}={n[key]} expected {target}')
 for name,c in current.items():
  b=baseline[name]
  for key in ['detected','typed']:
   if c[key]<b[key]:reasons.append(f'{name}.{key} regressed')
  for key in ['positive_extra','control_candidates','original_candidates']:
   if c[key]>b[key]:reasons.append(f'{name}.{key} increased')
  for key in ['not_verifiable_ids','failed_ids']:
   if not set(c[key])<=set(b[key]):reasons.append(f'{name}.{key} increased')
 result={'stage':a.stage,'baseline':baseline,'after':current,'identical_inputs_labels_responses':input_checks,'sufficient':not reasons,'remaining':reasons}
 write_json(stage/'gate.json',result);print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
