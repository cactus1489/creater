# Reels 안전 레이아웃

기존 Pipeline, ASS, FFmpeg 장면 정규화와 오디오 믹서를 사용한다.
첨부 가이드는 이번 대화에 전달되지 않았다. 기본 좌표는 조정 가능한 로컬
프리셋이며 Instagram의 공식 픽셀 규격이나 모든 기기에서의 가시성을 뜻하지 않는다.

## 적용과 호환성

명시적인 `--layout-config config/reels-layout.json`으로 적용한다.
설정이 없는 기존 실행과 `build_ass(plan)`은 원래 스타일·전체 화면 이미지
크롭 방식을 유지한다. 기존 ASS/영수증을 새 모양으로 바꾸거나 덮어쓰지 않는다.
새 레이아웃으로 만들려면 새 run_id를 사용한다. `{}` 설정은 안전 레이아웃의
기본값으로 확장된다. 오디오 설정이나 기존 장면 데이터에 임의 필드를 넣지 않는다.
Pipeline의 새 선택 필드 layout은 전용 검증기를 거친 바인딩만 허용한다.

| 구성 | 기본 좌표 / 값 |
|---|---|
| 영상 | 1080×1920 / 30fps |
| 상단 UI 회피 | y=0~180 |
| 하단 UI 회피 | y=1580~1920 |
| 왼쪽 여백 | 64px |
| 오른쪽 여백 + 버튼 회피 | 48px + 150px |
| 중요 콘텐츠 안전 범위 | x=64~882, y=180~1580 |
| 훅 제목 | x=64, y=220, w=818, h=240 |
| 이미지 | x=64, y=500, w=818, h=760 |
| 대사 자막 | x=64, y=1300, w=818, h=240 |

오른쪽 UI 회피와 일반 오른쪽 여백은 합산한다. JSON의 title/image/caption
영역은 모두 안전 범위 안에 있어야 하며 서로 겹치면 실패한다. UI 여백을 늘리면
해당 영역 좌표도 함께 조정해야 할 수 있다. 해상도와 FPS는 변경하지 않는다.

제목은 기존 plan.hook을 첫 장면 종료까지 별도 ASS Hook 레이어(2)에 표시한다.
대사 자막은 기존 scene.subtitle 및 장면 시작/종료를 그대로 Subtitle 레이어(1)에
사용한다. 음성 문장이나 자막 문장을 다시 작성하지 않는다. 서로 다른 subtitle이
명시된 기존 대본의 계약도 유지한다. 단어 단위 음성 정렬은 수행하지 않는다.

텍스트는 보수적인 글자 폭/행 높이로 줄바꿈하고 최소 글꼴 크기까지 줄인다.
제목은 기본 60→최소32px, 대사는 기본48→최소32px, 각각 최대3줄이다.
내용을 자르거나 생략하지 않으며 들어가지 않으면 LAYOUT_TEXT_OVERFLOW로
거부한다. 이 계산은 Malgun Gothic용 보수적인 em 범위이며 모든 Unicode
글리프의 실제 측정을 보장하지 않는다. ASS clip으로 추가 경계를 적용하고,
실제 FFmpeg 테스트에서 긴 한국어 텍스트의 렌더된 픽셀 범위를 확인한다.
기존과 동일하게 ASS 명령 문자를 안전하게 표시한다.

이미지/영상은 원본 비율을 보존하는 contain/pad 방식이다. 원본 크기보다
확대하지 않으며 크롭하지 않는다. 작은 원본은 작게 보일 수 있다. 배경 영역은
채우되 중요 소재와 자막은 분리한다. 색상 fallback은 기존 명시적 옵션을 유지한다.

## 기존 Heami 내레이션을 이용한 새 영상

프로젝트 루트 PowerShell에서 실행한다. 기존 Heami bundle은 읽기만 한다.

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'
$runId='layout_'+[guid]::NewGuid().ToString('N').Substring(0,10)
$ffmpeg=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
& '.\.venv\Scripts\python.exe' -B -m app.pipeline run --run-id $runId --topic '아침 챙겨 먹기' --duration 24 --mode local-mock --ffmpeg $ffmpeg --audio-config 'output/pipeline/heami_6a999b68dc/narration/narration.audio.json' --layout-config 'config/reels-layout.json' --json
& '.\.venv\Scripts\python.exe' -B -m app.pipeline resume --run-id $runId --json
```

기존 공유 Fake ledger의 한도가 있으면 종전대로 대기/차단한다. 검증 작업에서는
기존 작업에 영향을 주지 않도록 별도 jobs 검증 폴더의 RUNS_ROOT를 사용한다.
새 Heami bundle을 준비하려면 기존 offline-narration.md의 준비 절차를 사용한다.
Heami 엔진, WAV 형식, manifest, audio_config.voice, 길이 초과 및 해시는 변경하지 않는다.

## 저장 및 재개

render-XXX 아래에 별도 layout_manifest.json을 기록한다. 좌표, 폰트 크기,
줄바꿈 결과와 원문, 레이어 타이밍, 이미지 필터를 포함한다. Pipeline의
config_hash 및 렌더 단계 영수증은 레이아웃 바인딩과 이 파일의 SHA-256을
포함한다. 설정 파일 경로/바이트/설정이 달라지거나 manifest가 변조되면
재개를 차단한다. 중간 렌더 중 설정 변경도 게시 후 복구에 사용하지 않는다.

## 검증

```powershell
$env:SUNNY_TEST_FFMPEG=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
$env:SUNNY_TEST_HEAMI='1'
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_reel_layout*.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_narration.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```

실제 FFmpeg 테스트는 합성 도형의 크기/중심/비율과 긴 한국어 텍스트의 영역 내
흰색 픽셀을 검사한다. 테스트 이미지·색상만 사용하며 사용자 미디어는 읽지 않는다.
실제 Instagram UI 적합성, 모든 글꼴/이모지, 기기별 표시, 음성 청취 품질은 별도 확인이다.

## 다음 확장 지점 — 이번에는 미구현

- 장면 이미지 확대/축소·페이드·슬라이드: 기존 render_media_segments의 선택적
  레이아웃 필터에 별도 검증된 장면 효과를 추가하는 다음 버전을 검토한다.
- 장면별 제목/단어 강조: 기존 ASS 레이어/이벤트 생성 위치에 연결하되 실제
  발화 정렬을 확보하기 전에는 단어 타이밍을 추측하지 않는다.
- 효과음/전환: 기존 audio_arguments 믹서 및 장면 경계에 명시적인 로컬 효과음
  입력 계약을 추가하는 별도 단계로 진행한다. 현재 레이아웃 설정 스키마는 효과 필드를 거부한다.

온라인 실행, 업로드, 비용/승인, WSB 및 보안 구조는 변경하지 않는다.

## 실제 검증 자료

- MP4: `output/pipeline/layout_a81769bf50/render-001/reel.mp4`
- 레이아웃 manifest: 같은 폴더의 `layout_manifest.json`
- 프레임·FFprobe·재실행/재개 증거: `jobs/reels_layout_check_a81769bf50/evidence.json`
- 이 검증 run의 상태/공유 Fake ledger는 같은 검증 폴더의 runs/로 격리했다.
  일반 jobs/pipeline 실행과 구분하며 정확한 CLI bootstrap은 evidence.json의 commands에 있다.
- 24초, 720프레임, 1080×1920, 30fps, H.264/AAC, 영상·음성 길이 차이 0초,
  전체 디코딩 종료 코드 0. 원본 Heami WAV와 narration manifest는 재사용하고 변경하지 않았다.
- 재실행/resume 후 새 결과·영수증 44개 파일, 기존 Heami 파일 53개의 해시·수정 시각 불변.
- 신규 테스트 22개 통과. 전체 discovery 1,094개의 ID 목록을 4개 격리 프로세스의
  목록과 대조해 모두 실행: 1,089개 통과, 5개 심볼릭 링크 생성 불가로 건너뜀, 실패 0개.
- FFmpeg/Heami 실행 테스트는 하나의 그룹에서 순차 수행했다. 모듈 배정·로그·종료 코드와
  Skip 사유는 같은 검증 폴더의 regression_manifest.json, worker_*.log/json, regression.json에 있다.
- 추출한 0.5초/5초 프레임을 직접 확인했다. 실제 Instagram 앱 UI, 모든 Unicode/폰트와
  기기 조합, 음성 청취 품질은 이번 검증 범위가 아니다.
