import json,re
from pathlib import Path
from review_anomaly_v3.evaluation.object_comparison import PROTOCOL
from review_anomaly_v3.evaluation.object_review import write_review_index
PROTOCOL.update(max_new_requests=20,max_new_video_sec=120)
r=Path(__file__).resolve().parent
f=json.loads((r/'fresh-summary.json').read_text())
write_review_index(r,json.loads((r/'plan.json').read_text()),json.loads((r/'summary.json').read_text()))
html=(r/'review.html').read_text();pattern=r'(<script id="case-data" type="application/json">)(.*?)(</script>)';m=re.search(pattern,html,re.S);cases=json.loads(m.group(2));notes=json.loads((r/'analysis-notes.json').read_text())['notes']
for case in cases:
 if case['id'] in notes:case['observation']+=' '+notes[case['id']]
data=json.dumps(cases,ensure_ascii=False).replace('<',r'\u003c').replace('&',r'\u0026');html=html[:m.start(2)]+data+html[m.end(2):]
banner='<p class="intro">새 책·사람 계보 20개 · 고정 검출기 0.21.0<br>결함 검출·유형 5/8 · 정상 제작 대조 오탐 1건 · 결함 영상 추가 후보 1건<br>원본 2개는 사람 검수 전이며 모두 판단 근거 부족입니다. 검사 완료 상태여도 결함을 놓칠 수 있습니다.<br><a href="OBJECT_NEW_LINEAGES_2026-11-25.md">결과·누락 원인</a> · <a href="../switch-refinement-2026-11-25/index.html">이전 컵·손 비교</a></p>'
html=html.replace('<div class="toolbar"><label for="filter">',banner+'<div class="toolbar"><label for="filter">',1)
(r/'review.html').write_text(html);(r/'index.html').write_text(html)
