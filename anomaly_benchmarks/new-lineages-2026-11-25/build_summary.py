import json
from pathlib import Path
import numpy as np
from review_anomaly_v3.io import sha256_file,write_json
from review_anomaly_v3.evaluation.object_comparison import PROTOCOL,validate_plan
from review_anomaly_v3.pipeline import validate_artifacts
PROTOCOL.update(max_new_requests=20,max_new_video_sec=120)
r=Path('work/object-new-lineages-2026-11-25');plan=validate_plan(r);s=json.loads((r/'summary.json').read_text())
positive=[x for x in s['results'] if x['events']];controls=[x for x in s['results'] if x['stratum']=='controlled_synthetic' and not x['events']];originals=[x for x in s['results'] if x['stratum']=='lasot_original']
lineages={}
for name in plan['fresh_evaluation']['sequences']:
 p=[x for x in positive if x['lineage']=='lasot:'+name];n=[x for x in controls if x['lineage']=='lasot:'+name]
 lineages[name]={'events':len(p),'detected':sum(e['detected'] for x in p for e in x['events']),'type_matched':sum(e['code_detected'] for x in p for e in x['events']),'normal_controls':len(n),'normal_candidates':sum(x['displayed_candidates'] for x in n),'positive_unmatched':sum(x['unmatched_displayed_candidates'] for x in p)}
api=[json.loads(p.read_text()) for p in (r/'api').glob('*/request.json')];seed=[json.loads(p.read_text()) for p in (r/'seeds').glob('*/result.json')]
local=[x['local_timings_sec']['total_before_publication'] for x in s['results'] if x.get('local_timings_sec')]
for sample in plan['samples']:
 if (r/'reports'/sample['id']/'report.json').exists():validate_artifacts(r/'reports'/sample['id'])
f={'package_version':'0.21.0','samples':20,'positive_events':len(positive),'detected_events':s['detected_events'],'type_matched':sum(e['code_detected'] for x in positive for e in x['events']),'normal_controls':len(controls),'normal_control_candidates':s['control_candidates'],'unlabeled_originals':len(originals),'original_review_candidates':s['original_review_candidates'],'positive_unmatched_candidates':sum(x['unmatched_displayed_candidates'] for x in positive),'scope_status_counts':s['scope_status_counts'],'lineages':lineages,'api_requests':sum(x['logical_requests'] for x in api),'api_poll_sessions':sum(x['poll_sessions'] for x in api),'api_completed':sum(x['status']=='completed' for x in api),'seed_requests':sum(x['logical_requests'] for x in seed),'seed_completed':sum(x['status']=='completed' for x in seed),'seed_tokens':sum((x.get('usage_metadata') or {}).get('total_token_count',0) or 0 for x in seed),'seed_model_versions':sorted({x.get('model_version','unknown') for x in seed}),'local_p50_p95_sec':np.percentile(local,[50,95]).tolist() if local else None,'actual_billing_cost_usd':None,'plan_sha256':sha256_file(r/'plan.json'),'summary_sha256':sha256_file(r/'summary.json'),'scope':'Previously unused source lineages, same synthetic renderer. Originals lack human normal labels. No post-result tuning.'}
assert f['api_requests']<=20 and f['seed_requests']<=20
write_json(r/'fresh-summary.json',f)
print(json.dumps(f,ensure_ascii=False,indent=2))
for row in s['results']:print(row['id'],row['displayed_candidates'],[(e['detected'],e['code_detected']) for e in row['events']],row['coverage']['observability'],row['miss_diagnostics'])
