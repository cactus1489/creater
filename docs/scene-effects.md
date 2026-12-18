# 장면별 이미지 애니메이션과 로컬 효과음

기존 app.pipeline, scene_media의 FFmpeg 정규화, ASS, audio_arguments 믹서를
사용한다. 새 영상 엔진은 없다. 설정을 지정하지 않으면 기존 정적 렌더링과
오디오 필터가 유지된다. reels-layout.json, Heami 생성기와 narration manifest는 변경하지 않는다.

## 설정과 실행

새 선택 인자 `--effects-config`는 별도 JSON이다. 기존 장면 대본·레이아웃·
audio_config에 효과 필드를 삽입하지 않는다. 모든 깊이에서 알 수 없는 필드와
버전·잘못된 타입·중복/미등록 scene_id·시간 초과를 거부한다.

```json
{
  "version": 1,
  "scenes": [
    {
      "scene_id": 1,
      "animation": {"type": "zoom_in", "start_ms": 0, "duration_ms": 1200},
      "sound_effects": [
        {"type": "pop", "file": "assets/sfx/pop.wav", "at_ms": 800, "volume": 0.2}
      ]
    }
  ]
}
```

실제 장면 ID는 기존 대본의 정수 1~5다. 생략한 장면은 static과 빈 효과음 목록이다.
빈 `{}`도 같은 기본값을 사용한다. animation을 지정할 때 알려진 키만 허용하며
start_ms 기본값은 0, 비정적 효과 duration_ms 기본값은 1200이다.
static은 start_ms=0/duration_ms=0만 허용한다. 예시 설정은
config/reels-effects.example.json에 있으며 자동으로 효과음을 다운로드하거나 생성하지 않는다.

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'
$runId='effects_'+[guid]::NewGuid().ToString('N').Substring(0,10)
$ffmpeg=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
& '.\.venv\Scripts\python.exe' -B -m app.pipeline run --run-id $runId --topic '아침 챙겨 먹기' --duration 24 --mode local-mock --ffmpeg $ffmpeg --audio-config 'output/pipeline/heami_6a999b68dc/narration/narration.audio.json' --layout-config 'config/reels-layout.json' --effects-config 'config/reels-effects.example.json' --json
& '.\.venv\Scripts\python.exe' -B -m app.pipeline resume --run-id $runId --json
```

위 예시는 애니메이션만 적용한다. 효과음은 사용 권한이 있는 실제 로컬 파일과
sound_effects 항목을 명시적으로 지정해야 한다. 기존 공유 Fake ledger 정책은
그대로 적용된다. 검증용 run은 기존 데이터 보호를 위해 별도 runs/로 격리한다.

## 애니메이션

| 유형 | 동작 |
|---|---|
| static | 기존 정적 contain/pad 또는 미설정 레거시 렌더 |
| zoom_in | 영역 안에 들어오는 최대 이미지 크기의 약90%→100% |
| zoom_out | 약100%→90% |
| emphasis | 약90%→100%→90%의 한 번 확대 강조 |
| fade_in | 배경색에서 이미지가 등장 |
| fade_out | 이미지가 배경색으로 사라짐 |
| slide_up | 아래에서 영역 안으로 등장 |
| slide_down | 위에서 영역 안으로 등장 |

한 장면에는 하나의 애니메이션을 지정한다. start_ms/duration_ms는 장면 시작
기준이며 창이 장면 길이를 넘으면 ANIMATION_TIME_INVALID다. 영상은 30fps이므로
실제 화면 변화는 프레임 경계로 양자화된다. 원본 비율을 유지하고 최대 표시 크기는
원본 크기와 레이아웃 image 영역을 넘지 않는다. 줌은 여유를 둔 viewport 안에서
움직이며 이미지를 영구 크롭하지 않는다. 슬라이드 진입 중 영역 밖 부분은 마스킹한다.
화면 전체나 ASS 제목/자막을 움직이지 않는다.

비정적 이미지 효과에는 안전 레이아웃이 필요하다. H.264 픽셀 배치를 위해 image
영역의 x/y/width/height가 짝수여야 하며 그렇지 않으면 ANIMATION_VIEWPORT_NOT_EVEN이다.
현재 reels-layout.json 기본값은 이 조건을 만족한다. 이미지가 없는 색상 fallback이나
동영상 장면은 종전 렌더링을 유지하고 manifest에 skipped_no_image로 기록한다.
현재 애니메이션 대상은 정적 이미지다. 대본 문장·장면 시간·ASS 표시 타이밍은 바꾸지 않는다.

## 효과음과 음성 보존

- 유형은 pop/whoosh/ding/impact/tap이다. 이 값은 사용자가 붙이는 분류이며
  파일의 소리를 자동 판별하거나 내레이션의 의미를 자동 분석하지 않는다.
- file은 프로젝트 기준 경로다. assets/sfx, jobs, output 아래의 명시적인 로컬
  오디오 파일만 허용한다. assets/face, assets/voice, jobs/browser_profiles,
  외부/UNC/네트워크 드라이브·경로 이탈·링크 경로는 사용하지 않는다.
- 기존 오디오 프로브와 형식 허용 목록을 재사용한다. 검증 fixture는 PCM WAV다.
  다른 허용 형식은 실제 입력 파일을 같은 프로브로 확인해야 한다.
- at_ms는 장면 상대 시각이다. 전체 시각은 scene.start_ms+at_ms이며 adelay에
  반영한다. 효과음 전체가 장면 안에 들어와야 한다. 꼬리를 자르는 대신
  SFX_DURATION_EXCEEDS_SCENE으로 거부한다.
- volume은 0~0.25의 유한한 수다. 겹치는 효과음의 volume 합도 0.25를 넘지 못한다.
  장면당 최대8개다. 효과음 피크를 먼저0.12로 제한하고 volume을 적용한다.
- 음성이 있으면 효과음에만 sidechaincompress를 적용한다. 음성 트랙 자체를
  덕킹하지 않으며 기존 전체 믹서 리미터는 유지한다. 청취 균형의 보장은 별도 평가다.
- Heami 원본 WAV와 manifest는 읽기만 한다. 장면별 길이 초과, PCM 프레임과 해시
  검증을 계속 수행하며 기존 voice.wav를 자르거나 속도를 바꾸지 않는다.
- 효과음만 있는 영상도 기존 믹서로 생성할 수 있다. 효과음이 없으면 기존
  음성/BGM/무음 동작을 유지한다.

파일 누락은 SFX_FILE_MISSING, 손상/프로브 실패는 SFX_AUDIO_INVALID,
잘못된 경로는 SFX_PATH_INVALID, 중첩 음량 초과는 SFX_OVERLAP_VOLUME_EXCEEDED다.
Pipeline CLI는 안전한 오류 코드만 표시하고 내부 경로나 자료 내용을 오류로 노출하지 않는다.

## 저장과 재개

effects 바인딩은 원본 설정 경로/해시, 정규화된5장면 큐, 효과음 경로/해시/실제
길이/전체 배치 시각을 포함한다. config_hash 및 기존 영수증에 반영하고,
render-XXX/effects_manifest.json에 적용/생략 결과와 필터를 별도로 저장한다.
장면 누락·ID 불일치·설정/효과음 변경은 거부한다. 렌더 전후에 재검증하고
변경된 중간 결과는 effects_rejected로 보존한다. 완료 파일을 덮어쓰거나
바뀐 효과를 같은 run_id에 자동 적용하지 않는다. 새 연출에는 새 run_id를 쓴다.

## 검증 방법

```powershell
$env:SUNNY_TEST_FFMPEG=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
$env:SUNNY_TEST_HEAMI='1'
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_scene_effects*.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```

모의 단위 테스트는 TTS나 네트워크 없이 동작한다. 실제 FFmpeg 테스트는8가지
효과의 픽셀 경계/크기/위치/밝기, 효과음 배치/피크/덕킹, 기존 믹서 대비 음성
주파수 성분, 전체 디코딩을 확인한다. 실제 Heami 혼합 검증은 Windows에서 별도 opt-in이다.
초기 음성 레벨 테스트는 모노 원본 진폭과 기존 스테레오 출력의 진폭이 같다는
잘못된 가정을 수정했다. 동일 인코딩 조건의 기존 믹서 출력과 비교한다.

실제 생성 자료는 jobs/scene_effects_check_18020c1232 아래에 있다.
검토용 MP4는 output/pipeline/effects_18020c1232/render-001/reel.mp4다.
5개의 효과음은 다운로드/사용자 자료 없이 수학적 톤·노이즈로 만든 테스트 fixture다.
해당 폴더의 effects.json을 --effects-config에 지정하면 이 자료를 사용할 수 있다.
검증 run은 RUNS_ROOT를 같은 폴더의 runs/로 격리했다. 재실행 bootstrap은 evidence.json의
commands, 효과음 생성 출처/해시는 sfx_fixture_manifest.json에 저장한다.

이번에는 음성 의미/단어 타이밍 자동 분석, 장면당 복합 효과, 장면 간 xfade,
동영상 소스 애니메이션, 음향 청취 품질 및 실제 Instagram 기기 검증은 구현하지 않았다.
기존 승인·비용·외부 제출 차단, WSB 및 보안 구조는 변경하지 않는다.

## 실제 검증 결과

- 24초·720프레임·1080×1920·30fps·H.264/AAC. 영상·음성 길이 차이0초,
  전체 디코딩 종료 코드0. 새 영상에는5개 장면 효과와5개의 합성 로컬 효과음을 연결했다.
- 8가지 애니메이션은 별도 실제 FFmpeg 클립으로 각각 검증했다. 메인5장면 영상에는
  zoom_in/slide_up/emphasis/fade_in/zoom_out을 사용했다.
- 재실행/resume 후 새 결과·영수증·효과음 파일의 SHA-256과 수정 시각이 유지됐다.
  이전 Heami/레이아웃 결과물97개도 그대로 유지됐다.
- 신규 테스트37개 통과. 기존1,094개를 포함한 전체1,131개를 discovery ID 목록과
  대조한4개 격리 프로세스로 실행해1,126개 통과·5개 심볼릭 링크 생성 불가로 건너뜀·실패0개.
  실제 FFmpeg/Heami 테스트는 한 그룹에서 순차 실행했다.
- regression_manifest.json, worker_*.log/json, regression.json에 모듈 배정과 종료 코드,
  실패/Skip 사유를 기록한다. source_sha256.json은 최종 수정 범위 및 기존 결과물 불변성을 기록한다.
- 3.1초/4.2초 슬라이드 진입 전후와7.85초 강조 프레임을 직접 확인했다.
  청취를 통한 효과음 품질·의미 적합성·기기별 Instagram UI는 미검증이다.
