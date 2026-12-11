# test_text.png · 왼쪽 병 곡면 텍스트 편집 비교

2026-12-11 UTC. 입력 원본 1100×866. 출력 SVG/PNG 1152×890.

## 요청한 수정

- 가장 왼쪽 병: `스파클링` → `쿨링스파`
- 가장 왼쪽 병: `레몬에이드` → `LEMON`
- 가운데·오른쪽 병의 문구는 유지.

`index.html`을 브라우저에서 열면 단계별 PNG를 비교할 수 있습니다. 터미널에서 이미지 미리보기가 지원되지 않으면 이 폴더를 PC로 내려받아 열어주세요.

## 확보 자료

| 파일 | 의미 |
|---|---|
| source.png | 서버에 보관된 test_text.png 원본 |
| prompt.txt / request.json | 원래 작업과 동일한 생성 프롬프트·모델 설정 |
| model-original.svg | **모델 응답에서 추출한 바이트 그대로의 원본 SVG** |
| model-preview.png | 모델이 같은 응답으로 반환한 PNG 미리보기 |
| response-metadata.json | 응답 ID, 완료 사유, 소요 시간, 사용량, 파트별 파일 |
| model-c0-p*.svg/png/txt | 모델의 비사고 응답 파트 원본. 위 대표 파일과 중복되는 SVG/PNG도 보존 |
| processed.svg | 입력 크기 제한만 128MiB로 높인 서비스 처리 결과 |
| scene-metadata.json | 텍스트 15개·객체 7개의 편집 메타데이터 |
| model-original-render.png | 원본 SVG를 Chromium에서 렌더링한 이미지 |
| model-original-fontmatched-render.png | 원본 SVG에 서비스와 같은 한글 대체 폰트를 적용한 비교 이미지 |
| processed-fontmatched-render.png | 처리된 SVG에 동일 폰트 대체를 적용한 비교 이미지 |
| before-editor.png / after-editor.png | 실제 프런트엔드 편집기에서 수정 전후 화면. 선택 테두리는 숨김 |
| before-editor-dom.svg / after-editor-dom.svg | 실제 편집 화면의 SVG DOM 직렬화 |
| before-download.svg / after-download.svg | 실제 SVG 다운로드 버튼으로 받은 결과 |
| before-download.png / after-download.png | 실제 PNG 다운로드 버튼으로 받은 결과 |
| *-structure.xml | 이미지 데이터·내장 폰트를 축약한 구조 검토용 사본. 렌더링용 원본이 아님 |
| svg-analysis.json | 단계별 필터·텍스트·효과 연결 및 SHA-256 |
| image-comparison.json | 단계별 PNG 픽셀 비교 |
| browser-review.json | 선택한 왼쪽 요소 ID, 수정 내용, 브라우저 오류 기록 |
| previous-job/ | 이전 test_text.png 작업의 처리된 SVG와 모델 PNG. 모델 원본 SVG가 아님 |
| scripts/ | 재현·분석 도구, 편집 코드 사본, 사용한 폰트·라이선스 |

## 수행 결과

- Nano Banana 3 유료 생성 호출 **1회**, 자동 재시도 없음. 생성 응답 시간 약 561초. 완료 사유 STOP.
- 모델 원본 SVG는 **68,325,412바이트(약 65.16MiB)**. 기존 서비스 입력 한도 67,108,864바이트(64MiB)를 초과하여 원래 처리 과정에서는 거절됨. `processing-error.txt`에 당시 오류를 보존.
- 테스트 복사본에서 입력 한도를 128MiB로 올린 뒤 다른 검증을 유지하여 처리 성공. 처리본은 87,809,826바이트(약 83.74MiB). 참조 요소 펼치기 등으로 원본보다 커짐.
- 이후 사용자 요청에 따라 저장소의 운영 코드 `backend/app/editable_svg.py`도 128MiB로 변경. 변경된 실제 코드의 처리 결과가 테스트 복사본과 동일함을 확인. 관련 테스트 **18개 통과**. **커밋·푸시·배포는 수행하지 않음**.
- 원본·처리본·다운로드 전후에 필터 5개, `feDisplacementMap` 3개가 모두 존재. 세 병의 곡면 효과 `warp-bottle-lemon/cherry/muscat`은 scale=14.
- 수정된 `쿨링스파`, `LEMON`은 왼쪽 병의 곡면 필터와 마스크 아래에 계속 연결됨. 이번 결과에서는 텍스트 수정 과정에서 곡면 필터가 제거되지 않음.
- 수정 전후 PNG 차이는 왼쪽 문구 영역 (x=110~278, y=319~402)의 4,937픽셀. 가운데·오른쪽 영역은 픽셀 단위로 동일.
- 브라우저 오류 0건. 편집·다운로드 과정의 모델 생성 호출 0회. 처음 결과를 로컬 HTTP로 재생해 실제 프런트엔드를 사용함.

## 해석과 한계

원본 SVG에도 곡면 효과가 있으며 수정 후에도 보존됩니다. 다만 이것은 곡률의 시각적 강도가 원본 사진과 완전히 같다는 보장은 아닙니다. 이번 모델 PNG에서도 큰 글자는 비교적 평평하게 보이며, 강도·표면 맵·폰트에 따라 결과가 달라질 수 있습니다.

원본과 서비스 처리본의 폰트 대체 렌더링은 완전히 같지 않습니다(차이 9,433픽셀). 서비스는 CSS를 속성으로 바꾸고 use 참조를 펼치며 일부 속성을 정리합니다. 이 비교만으로 차이의 원인을 모두 확정하지 않았습니다. 모델 렌더러와 로컬 브라우저의 폰트 환경도 다릅니다. 원본 바이트는 변경하지 않았으며 폰트 대체는 비교용 렌더링에만 적용했습니다.

초기 브라우저 자동화에서 대용량 SVG를 응답 모킹 메시지로 전달할 때 브라우저가 종료되었습니다. 편집기 데이터는 로컬 HTTP 서버에서 실제 응답으로 전달하는 방식으로 바꾸어 최종 검증에 성공했습니다. `review-svg-editor-only.cjs`와 `serve-svg-test.py`가 성공한 편집 검증 조합입니다. 생성 재시도는 하지 않았습니다.

기준 저장소 커밋: 7d7b47bcba8775c4a4ef1657a3c0fad5231b08b7. 해당 커밋에 SVG 입력 한도 변경(64→128MiB)을 적용한 상태로 검증했습니다.
