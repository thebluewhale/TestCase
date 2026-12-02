"""고정된 개발 비교·미사용 평가를 집계한다. 검출/라벨/추론은 변경하지 않는다."""
import html
import json
import re
import shutil
from pathlib import Path

from review_anomaly_v3.evaluation.object_comparison import detector_fingerprint
from review_anomaly_v3.evaluation.object_review import write_review_index
from review_anomaly_v3.io import sha256_file, write_json
from review_anomaly_v3.pipeline import validate_artifacts

base=Path('work/object-sequential-2026-11-25')
hold=Path('work/object-sequential-holdout-2026-11-25')
final=base/'stage4-r2'
meta=Path('benchmarks/reports/object_sequential_refinement_2026-11-25')
meta.mkdir(exist_ok=True)
read=lambda p:json.loads(p.read_text())
freeze=read(base/'freeze.json')
assert freeze['detector_files_sha256']==detector_fingerprint()==read(hold/'plan.json')['detector_files_sha256']
assert read(final/'gate.json')['sufficient']


def metrics(root):
 s=read(root/'summary.json');pos=[r for r in s['results'] if r['events']];normal=[r for r in s['results'] if r['stratum']=='controlled_synthetic' and not r['events']];original=[r for r in s['results'] if r['stratum']=='lasot_original']
 return dict(samples=len(s['results']),positive_events=sum(len(r['events']) for r in pos),detected=sum(e['detected'] for r in pos for e in r['events']),typed=sum(e['code_detected'] for r in pos for e in r['events']),normal_controls=len(normal),control_candidates=sum(r['displayed_candidates'] for r in normal),positive_extra=sum(r['unmatched_displayed_candidates'] for r in pos),originals=len(original),original_candidates=sum(r['displayed_candidates'] for r in original),not_verifiable_ids=[r['id'] for r in s['results'] if r['coverage']['observability']!='verifiable'],failed_ids=[r['id'] for r in s['results'] if r['execution'] in ['failed','unrun']])


stages=[]
for name in ['stage1','stage2','stage3','stage3-r2','stage3-r3','stage4','stage4-r2']:
 g=read(base/name/'gate.json');stages.append(g)
 out=meta/name;out.mkdir(exist_ok=True)
 for filename in ['gate.json']:
  shutil.copy2(base/name/filename,out/filename)
 for filename in ['plan.json','plan.sha256','config.json','summary.json']:
  shutil.copy2(base/name/'new'/filename,out/filename)
 log=base/(name+'-tests.txt')
 if log.exists():shutil.copy2(log,out/'tests.txt')
for filename in ['freeze.json','acceptance.json','controller.py','holdout_runner.py','build_results.py','full-tests.txt','isolation-tests.txt','lint.txt','format.txt','install.txt']:
 shutil.copy2(base/filename,meta/filename)
comparisons={}
for name,parent in [('new','object-new-lineages-2026-11-25'),('cup','object-switch-refinement-2026-11-25'),('legacy','object-switch-regression-2026-11-25')]:
 before=Path('work')/parent;after=final/name
 old={r['id']:r for r in read(before/'summary.json')['results']};new={r['id']:r for r in read(after/'summary.json')['results']}
 rows=[]
 for sid,a in new.items():
  b=old[sid];row=dict(id=sid,before_candidates=b['displayed_candidates'],after_candidates=a['displayed_candidates'],before_detected=sum(e['detected'] for e in b['events']),after_detected=sum(e['detected'] for e in a['events']),before_typed=sum(e['code_detected'] for e in b['events']),after_typed=sum(e['code_detected'] for e in a['events']),before_coverage=b['coverage']['observability'],after_coverage=a['coverage']['observability'])
  if name!='new':assert row['after_candidates']<=row['before_candidates'] and row['after_detected']>=row['before_detected'] and row['after_typed']>=row['before_typed'] and row['before_coverage']==row['after_coverage']
  rows.append(row)
  validate_artifacts(after/'reports'/sid)
 comparisons[name]=dict(before=metrics(before),after=metrics(after),files=rows)
 write_review_index(after,read(after/'plan.json'),read(after/'summary.json'))
 (after/'index.html').write_text((after/'review.html').read_text())
 out=meta/name;out.mkdir(exist_ok=True)
 for filename in ['plan.json','plan.sha256','config.json','summary.json']:
  shutil.copy2(after/filename,out/filename)
write_json(meta/'comparison.json',comparisons)
write_json(meta/'stages.json',stages)

h=metrics(hold)
assert h['samples']==20 and not h['failed_ids']
for sample in read(hold/'plan.json')['samples']:validate_artifacts(hold/'reports'/sample['id'])
api=[read(p) for p in (hold/'api').glob('*/request.json')];seed=[read(p) for p in (hold/'seeds').glob('*/result.json')]
assert len(api)==len(seed)==20 and all(r['status']=='completed' for r in api)
assert all(r['status'] in ['completed','failed'] for r in seed)
assert sum(r['logical_requests'] for r in api)<=20 and sum(r['logical_requests'] for r in seed)<=20
write_json(meta/'verification.json',dict(version='0.25.1',development_unique_clips=59,stage_benchmark_passes=7,development_inference_runs=413,full_tests=414,isolated_tests=199,final_old_per_file_no_regression=True,new_vi_requests=sum(r['logical_requests'] for r in api),new_seed_requests=sum(r['logical_requests'] for r in seed),seed_failed=sum(r['status']=='failed' for r in seed),holdout= h,detector_frozen=True,tuning_after_holdout=False,actual_billing_usd=None))
write_json(hold/'final-metrics.json',h)
hmeta=Path('benchmarks/reports/object_sequential_holdout_2026-11-25');hmeta.mkdir(exist_ok=True)
for filename in ['plan.json','plan.sha256','config.json','input-verification.json','summary.json','final-metrics.json','fresh_runner.py','run-1.log','analysis-notes.json','evaluate.log']:
 shutil.copy2(hold/filename,hmeta/filename)
for p in sorted(hold.glob('run-*.log')):shutil.copy2(p,hmeta/p.name)
write_review_index(hold,read(hold/'plan.json'),read(hold/'summary.json'))
(hold/'index.html').write_text((hold/'review.html').read_text())
for root,title,extra in [(final/'new','단계별 개선 완료 — 동일 책·사람 20개','결함·유형 8/8 · 정상 대조 오탐 0 · 중복 0'),(hold,'미사용 책·사람 20개 — 0.25.1 고정',f"결함 {h['detected']}/8 · 유형 {h['typed']}/8 · 정상 대조 오탐 {h['control_candidates']} · 양성 추가 후보 {h['positive_extra']}")]:
 body=(root/'review.html').read_text();banner=f'<p class="intro"><strong>{title}</strong><br>{extra}<br>원본 2개는 사람 검수 전입니다. 합성 대조 평가이며 실제 AI 결함의 일반 성능을 뜻하지 않습니다.<br><a href="../sequential-refinement-2026-11-25/comparison.html">개선 전후·단계별 보고서</a> · <a href="../sequential-holdout-2026-11-25/index.html">미사용 평가</a> · <a href="../sequential-refinement-2026-11-25/index.html">동일 영상 개선 결과</a></p>'
 body=body.replace('<div class="toolbar"><label for="filter">',banner+'<div class="toolbar"><label for="filter">',1)
 if (root/'analysis-notes.json').exists():
  pattern=r'(<script id="case-data" type="application/json">)(.*?)(</script>)'
  match=re.search(pattern,body,re.S);cases=json.loads(match.group(2));notes=read(root/'analysis-notes.json')['notes']
  for case in cases:
   if case['id'] in notes:case['observation']+=' '+notes[case['id']]
  payload=json.dumps(cases,ensure_ascii=False).replace('<',r'\u003c').replace('&',r'\u0026')
  body=body[:match.start(2)]+payload+body[match.end(2):]
 for f in ['index.html','review.html']:(root/f).write_text(body)

stage_rows=''.join(f"<tr><td>{g['stage']}</td><td>{g['after']['new']['detected']}/8</td><td>{g['after']['new']['typed']}/8</td><td>{g['after']['new']['control_candidates']}</td><td>{g['after']['new']['positive_extra']}</td><td>{'충족' if g['sufficient'] else '미충족'}</td></tr>" for g in stages)
file_rows=''.join(f"<tr><td>{html.escape(r['id'])}.mp4</td><td>{r['before_candidates']} → {r['after_candidates']}</td><td>{r['before_detected']} → {r['after_detected']}</td><td>{r['before_typed']} → {r['after_typed']}</td></tr>" for r in comparisons['new']['files'])
page=f'''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>객체 검수 개선 전후</title><style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:30px auto;padding:0 18px;line-height:1.7;color:#17243a}}table{{border-collapse:collapse;width:100%;margin:20px 0}}th,td{{border:1px solid #ccd5df;padding:8px;text-align:left}}th{{background:#edf3fa}}.scroll{{overflow:auto}}a{{color:#1255b0}}</style><h1>객체 소실·급변: 단계별 개선 전후</h1><p>동일 59개 개발 영상을 매 단계 평가했습니다. 최신 책·사람 20개에서 검출·유형 8/8, 정상 대조 오탐 0, 양성 추가 후보 0과 기존 39개 결과 유지가 중단 기준입니다. <b>4번 보정판에서 충족해 구현을 멈췄습니다.</b></p><p><a href="index.html">동일 영상 최종 결과</a> · <a href="../new-lineages-2026-11-25/index.html">개선 전 0.21.0</a> · <a href="../sequential-holdout-2026-11-25/index.html">미사용 영상 결과</a></p><h2>같은 책·사람 20개</h2><p>개선 전: 검출·유형 5/8, 정상 대조 오탐 1, 양성 추가 후보 1. 1번에서 사람 결함을 복구했지만 가림 오탐과 중복이 생겼습니다. 2번이 가림 오탐을 제거했고, 3번은 배경이 섞인 박스와 경계 위치 오차를 보정한 뒤 퇴장 오탐을 제거했습니다. 4번이 같은 실제 변화의 중복을 묶었습니다. r2/r3는 동일 단계 내부 보정이며 실패 결과도 보존했습니다.</p><div class="scroll"><table><tr><th>실행</th><th>검출</th><th>유형</th><th>정상 대조 오탐</th><th>양성 추가 후보</th><th>중단 기준</th></tr>{stage_rows}</table></div><h2>기존 39개 회귀</h2><p>컵·손 18개와 책·물병 21개 모두 사건·유형 각 8/8, 정상 제작 대조 오탐 0, 추가 후보 0을 유지했습니다. 기존 원본 책/물병 오탐 2건은 남아 있습니다. 판단 근거 부족은 각 3개·5개로 유지했습니다. <a href="regression-cup/index.html">컵·손</a> · <a href="regression-legacy/index.html">책·물병</a></p><h2>미사용 평가 (별도 입력)</h2><p>book-11/person-10, 원본 2개·정상 제작 대조 10개·합성 결함 8개. 검출 {h['detected']}/8, 유형 {h['typed']}/8, 정상 대조 오탐 {h['control_candidates']}, 양성 추가 후보 {h['positive_extra']}. 원본 후보 {h['original_candidates']}건은 사람 검수 전이며 오탐으로 확정하지 않았습니다. 결과 후 코드를 조정하지 않았습니다.</p><h2>파일별 개선 전후</h2><p>정상/원본 행의 검출·유형 0은 정답 결함이 없다는 뜻이며, 원본 정상 확인을 뜻하지 않습니다.</p><div class="scroll"><table><tr><th>파일</th><th>후보 수 전→후</th><th>정답 검출 전→후</th><th>유형 일치 전→후</th></tr>{file_rows}</table></div><p>전체 테스트 414개, v3만 분리 설치한 객체 테스트 199개 통과. 실제 AI 결함·자연스러운 비강체 운동·다른 합성 방식은 아직 별도 검증이 필요합니다. 이번 대상 외의 검수 기능은 변경하지 않았습니다.</p></html>'''
(final/'new/comparison.html').write_text(page)
print(json.dumps(dict(development=metrics(final/'new'),holdout=h),ensure_ascii=False,indent=2))
