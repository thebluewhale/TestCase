import json
import shutil
from pathlib import Path

import av
from review_anomaly_v3.evaluation.object_comparison import PROTOCOL, detector_fingerprint, validate_plan
from review_anomaly_v3.io import sha256_file, write_json

base=Path('work/object-sequential-2026-11-25')
hold=Path('work/object-sequential-holdout-2026-11-25')
final=base/'stage4-r2'
meta=Path('benchmarks/reports/object_sequential_refinement_2026-11-25')
hmeta=Path('benchmarks/reports/object_sequential_holdout_2026-11-25')
read=lambda p:json.loads(p.read_text())
assert read(base/'freeze.json')['detector_files_sha256']==detector_fingerprint()
PROTOCOL.update(read(hold/'plan.json')['protocol']);plan=validate_plan(hold)
media=[]
for s in plan['samples']:
 with av.open(str(hold/s['video'])) as container:
  frames=list(container.decode(video=0));times=[float(f.pts*f.time_base) for f in frames]
 assert len(frames)==180 and max(abs(t-i/30) for i,t in enumerate(times))<1e-6
 assert frames[0].width==s['width'] and frames[0].height==s['height']
 if s.get('source_mapping'):assert sha256_file(hold/s['source_mapping'])==s['source_mapping_sha256']
 media.append(dict(id=s['id'],frames=len(frames),width=frames[0].width,height=frames[0].height,source_sha256=sha256_file(hold/s['video'])))
write_json(hold/'media-verification.json',dict(decoded_frames=sum(r['frames'] for r in media),samples=media))
shutil.copy2(hold/'media-verification.json',hmeta/'media-verification.json')
inputs=Path('benchmarks/object_temporal/comparison_sequential_holdout_2026-11-25');inputs.mkdir(exist_ok=True)
for name in ['plan.json','plan.sha256','config.json','input-verification.json']:
 shutil.copy2(hold/name,inputs/name)
for folder in ['labels','maps']:
 shutil.copytree(hold/folder,inputs/folder,dirs_exist_ok=True)
(inputs/'README.md').write_text('''# 순차 개선 후 미사용 계보 평가 (2026-11-25)

0.25.1 동결, book-11/person-10 원본 2·정상 제작 대조 10·결함 8, 총 20개.
기존 7개 계보·영상/원본 프레임 해시와 중복 없음. 사각형 크롭·같은 합성 렌더러이며 실제 AI 결함이 아니다.
원본 2개는 사람 검수 전, 원본 촬영 FPS는 미확인이다. 지정 30fps·6초 영상이다.
VI 20회/120초·첫 프레임 탐색 20회·동시 영상 2개 상한. 기대 코드·시간 ±0.25초·IoU ≥0.2 채점 유지.
추론 뒤 코드/모델/정답/영상 교체 및 실패 탐색 재요청 없음. 검출/유형 3/8, 정상 대조 오탐 1·추가 0.
[결과·한계](../../reports/OBJECT_SEQUENTIAL_HOLDOUT_2026-11-25.md),
[동일 입력 개선](../../reports/OBJECT_SEQUENTIAL_REFINEMENT_2026-11-25.md).

재집계는 서비스 디렉토리에서 `work/object-sequential-2026-11-25/holdout_runner.py evaluate`.
runner가 20개 계획의 명시적 예산을 설정한다. 작은 입력/라벨/매핑만 Git에 보존하고 영상·응답은 제외한다.
''')
for root,report in [(final/'new','OBJECT_SEQUENTIAL_REFINEMENT_2026-11-25.md'),(hold,'OBJECT_SEQUENTIAL_HOLDOUT_2026-11-25.md')]:
 shutil.copy2(Path('benchmarks/reports')/report,root/report)
 (root/'README.md').write_text(f'# 객체 소실·급변 검수\n\n[index.html](index.html)의 파일명을 선택하면 검사/정상 대조 영상과 근거를 볼 수 있습니다.\n\n[결과와 한계]({report}). 원본 2개는 사람 검수 전입니다. 이전 평가를 보존했습니다.\n')
shutil.copytree(meta,final/'new'/meta.name,dirs_exist_ok=True)
shutil.copytree(hmeta,hold/hmeta.name,dirs_exist_ok=True)
shutil.copytree(final/'source',final/'new/detector_source',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
root=Path('/home/jh_marc.kim/TestCase/anomaly_benchmarks')
dev=root/'sequential-refinement-2026-11-25';fresh=root/'sequential-holdout-2026-11-25'
assert not dev.exists() and not fresh.exists()
shutil.copytree(final/'new',dev)
shutil.copytree(final/'cup',dev/'regression-cup')
shutil.copytree(final/'legacy',dev/'regression-legacy')
shutil.copytree(hold,fresh)
for name in ['index.html','review.html','README.md','copy_manifest.json']:
 p=root/name
 if p.exists():shutil.copy2(p,root/(p.stem+'-before-sequential-2026-11-25'+p.suffix))
redirect='<!doctype html><html lang="ko"><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=sequential-holdout-2026-11-25/index.html"><title>미사용 평가</title><a href="sequential-holdout-2026-11-25/index.html">최신 미사용 평가 열기</a></html>'
for name in ['index.html','review.html']:(root/name).write_text(redirect)
(root/'README.md').write_text('''# 객체 소실·급변 검수

- [최신 미사용 평가: book-11/person-10](sequential-holdout-2026-11-25/index.html): 검출·유형 3/8, 정상 제작 대조 오탐 1·추가 0.
- [단계별 개선 전후 보고서](sequential-refinement-2026-11-25/comparison.html): 동일 59개 평가, 최신 개발 20개 8/8·오탐/중복 0 및 기존 39개 유지 후 구현 중단.
- [동일 책·사람 최종 영상](sequential-refinement-2026-11-25/index.html)
- [개선 전 0.21.0](new-lineages-2026-11-25/index.html)

0.25.1을 고정한 미사용 평가 후 추가 구현은 하지 않았습니다. 새 원본 2개는 사람 검수 전이며,
보조 탐색 응답 검증 실패 원본 1개를 포함해 판단 근거 부족 3/20입니다. 이전 모든 리포트는 보존했습니다.
''')
files={}
for src,dst in [(final/'new',dev),(final/'cup',dev/'regression-cup'),(final/'legacy',dev/'regression-legacy'),(hold,fresh)]:
 for p in src.rglob('*'):
  if p.is_file():
   target=dst/p.relative_to(src);digest=sha256_file(p);assert sha256_file(target)==digest
   files[str(target.relative_to(root))]=digest
write_json(root/'copy_manifest.json',dict(active_report='sequential-holdout-2026-11-25/index.html',comparison_report='sequential-refinement-2026-11-25/comparison.html',previous_report='new-lineages-2026-11-25/index.html',files_sha256=files,browser_verified=False))
print(dict(destination=str(root),files_verified=len(files),frames_verified=3600,previous_preserved=True))
