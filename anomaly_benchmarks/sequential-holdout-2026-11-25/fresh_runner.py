"""단계별 개선 최종판 고정, book-11/person-10 미사용 계보 20개 평가. 결과 후 조정 없음."""
import argparse, importlib.util, json, shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.evaluation.object_comparison import validate_plan, detector_fingerprint, evaluate
spec=importlib.util.spec_from_file_location('fresh',Path('scripts/fresh_object_comparison.py'));fresh=importlib.util.module_from_spec(spec);spec.loader.exec_module(fresh)
fresh.SEQUENCES=('book-11','person-10');fresh.VARIANTS=tuple(fresh.KINDS)
fresh.PROTOCOL.update(max_new_requests=20,max_new_video_sec=120)
r=Path('work/object-sequential-holdout-2026-11-25');previous=Path('work/object-sequential-2026-11-25/stage4-r2/new')
p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','run','evaluate']);args=p.parse_args()
if args.action=='prepare':
 histories=[];used=set();videos=set();frames=set()
 for path in sorted(Path('work').glob('**/plan.json')):
  d=json.loads(path.read_text());samples=d.get('samples',[])
  if not any('lineage' in s for s in samples):continue
  used.update(s['lineage'] for s in samples if 'lineage' in s);videos.update(s['video_sha256'] for s in samples if 'video_sha256' in s)
  histories.append({'path':str(path),'sha256':sha256_file(path)})
  for s in samples:
   if s.get('source_mapping') and (path.parent/s['source_mapping']).exists():
    frames.update(row['source_sha256'] for row in json.loads((path.parent/s['source_mapping']).read_text()))
 assert not used & {'lasot:'+s for s in fresh.SEQUENCES}
 plan=fresh.prepare(r,Path('benchmarks/object_temporal/lasot/sequences'),previous)
 assert not videos & {s['video_sha256'] for s in plan['samples']}
 newframes={row['source_sha256'] for path in (r/'maps').glob('*.json') for row in json.loads(path.read_text())}
 assert not frames & newframes
 assert plan['detector_files_sha256']==json.loads((previous/'plan.json').read_text())['detector_files_sha256']
 assert (r/'config.json').read_bytes()==(previous/'config.json').read_bytes()
 shutil.copy2(__file__,r/'fresh_runner.py')
 plan['runner_sha256']=sha256_file(r/'fresh_runner.py')
 plan['fresh_evaluation'].update(version='fresh-lineages-v2',excluded_previous_lineages=sorted(used),max_vi_submissions=20,max_seed_submissions=20,video_sec=120,cut_control='included for both lineages',previous_plans=histories,source_frame_overlap=0,prior_source_frame_hashes_checked=len(frames))
 write_json(r/'plan.json',plan);(r/'plan.sha256').write_text(sha256_file(r/'plan.json')+'\n');validate_plan(r)
 write_json(r/'input-verification.json',{'samples':len(plan['samples']),'prior_plans':len(histories),'excluded_lineages':sorted(used),'source_frame_hashes_checked':len(frames),'new_frame_hashes':len(newframes),'source_frame_overlap':0,'video_hash_overlap':0,'detector_and_config_equal_to_final_stage':True})
 print({'prepared_samples':len(plan['samples']),'sequences':fresh.SEQUENCES},flush=True)
elif args.action=='run':
 plan=validate_plan(r)
 with ThreadPoolExecutor(max_workers=2) as pool:
  jobs={pool.submit(fresh.run_sample,r,s,'dev-comfyui','asia-east1'):s['id'] for s in plan['samples']}
  for future in as_completed(jobs):
   try:result=future.result()
   except Exception as e:result={'id':jobs[future],'error_type':type(e).__name__,'error':str(e)[:400]}
   print(json.dumps(result,ensure_ascii=False),flush=True)
else:
 summary=evaluate(r);print({k:summary[k] for k in ['samples','detected_events','control_candidates','original_review_candidates','scope_status_counts']},flush=True)
