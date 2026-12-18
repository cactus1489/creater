# Sunny AI Reels Agent

인스타그램 계정 **@in_._._sunny**를 위한 한국어 릴스 자동 제작 프로젝트입니다.

목표는 Codex에 “오늘의 릴스 제작해 줘.”라고 요청하면 하루 1개의 릴스를 제작하는 것입니다. 현재는 템플릿 Mock 대본을 JSON으로 만들고, 해당 JSON의 장면 시간·자막을 FFmpeg 로컬 영상으로 렌더링할 수 있습니다. 매일 제작하는 전체 자동화는 아직 없습니다. 기존 15초 샘플 CLI도 유지합니다.

## 콘텐츠 기준

- 주제: 현실적인 다이어트, 생활습관, 작은 습관
- 대상: 다이어트와 건강한 생활습관에 관심 있는 사람
- 분위기: 자연스럽고 친근한 직장인 일상
- 길이: 20~30초 / 화면 비율: 9:16 / 언어: 한국어
- 과장된 다이어트 효과, 근거 없는 의학적 주장, 결과 보장을 사용하지 않습니다.

향후 실제 얼굴과 목소리를 활용하는 AI 아바타형, 출근·식사·운동·산책 등의 일상 브이로그형, 실제 제품 자료를 활용하는 제품 소개형을 지원할 예정입니다. 세 유형 모두 아직 구현되지 않았습니다.

## 현재 상태

- 프로젝트 경로: `D:\dev\AI\Sunny-AI-Reels`
- 요청한 하위 폴더 21개와 `README.md`, `AGENTS.md`를 준비했습니다.
- 기본 Python 프로젝트 메타데이터와 외부 의존성 없는 uv 설정이 있습니다. Git 루트는 `D:/dev/AI/Sunny-AI-Reels`이며 `.venv`의 Python 3.12.13 실행을 검증했습니다.
- `app/editor/local_reel.py`에서 단색 배경·하단 한국어 자막의 무음 Mock MP4 생성 및 ffprobe 규격 검증을 구현했습니다. 표준 라이브러리 테스트 8개와 실제 렌더링을 통과했습니다.
- `app/planner/reel_plan.py`에서 주제·길이 입력, 제목·후킹·전체 대본·장면·캡션·해시태그 생성과 JSON 저장을 구현했습니다. 별도 Mock Provider를 사용하며 전체 테스트 22개(기존 8개 + 대본 14개)가 통과했습니다.
- `app/editor/script_reel.py`는 대본 JSON의 20~30초 타임라인과 장면별 자막·로컬 이미지/영상을 새 작업 폴더의 MP4로 렌더링합니다. 기존 32개 + 미디어 경로 8개 + 실제 FFmpeg 회귀 2개, 총 42개 테스트가 통과했습니다. 미디어 누락 시 기본 중단하며, 이전 배경색 모드는 명시 옵션으로 유지합니다.
- `app/image_generator/`는 장면별 프롬프트, 비개인 Mock PNG, 실패/재시도 보고서와 렌더링용 별도 JSON을 생성합니다. 실제 AI 이미지 서비스는 연결하지 않았습니다. 기존 42개와 새 이미지 테스트 14개, 총 56개가 통과했습니다.
- `.env.example`, `.gitignore`, `pyproject.toml`을 작성했습니다. Python 요구 버전은 `>=3.12`입니다.
- `assets/face/original/`에서 로컬 사진 파일을 확인했습니다. 자동으로 선택하거나 외부에 전송하지 않습니다. 이번 미디어 검증에는 개인정보 없는 기하학적 테스트 이미지와 테스트 영상을 사용합니다.
- `output/test_reel.mp4`는 FFmpeg로 만든 로컬 샘플입니다. 외부 AI 연결, 유료 API 호출, 실제 얼굴·목소리 사용, 음성 생성은 하지 않았습니다.

## Playwright 브라우저 세션 준비

`app.flow.browser_session`은 기존 Flow Adapter·ledger·파이프라인과 분리된 세션 준비 모듈입니다. 현재 `.venv`에는 Playwright가 설치되지 않았으며 패키지나 브라우저를 자동 설치하지 않습니다. 실제 브라우저 실행·Flow 접속·로그인은 아직 검증하지 않았습니다.

다음 명령은 설정만 출력합니다. 브라우저·프로필·잠금 파일을 만들지 않습니다.

```powershell
python -B -m app.flow.browser_session prepare --profile-name sunny --manual-login
```

전용 프로필은 Git 제외 대상인 `jobs/browser_profiles/<profile-name>/`입니다. Chrome 기본 프로필, 외부 경로, 경로 이탈 및 파일시스템 리디렉션을 허용하지 않습니다. 현재 단계에서는 기존 프로필을 읽거나 재사용하지 않습니다. 프로필을 자동 삭제하지도 않으므로 향후 빈 화면 실행을 반복할 때는 새 이름을 사용합니다.

아래는 Playwright와 브라우저 설치를 별도 승인·준비한 후 사용하는 **오프라인 빈 화면 실행** 명령입니다. 이번 작업에서는 실행하지 않았습니다.

```powershell
python -B -m app.flow.browser_session open-blank --profile-name sunny_blank_001 --approve-browser-launch
```

명시적 실행 옵션이 없으면 차단합니다. 창은 표시되지만 offline 모드, 요청 중단, Service Worker 차단, 다운로드 금지를 적용하고 `about:blank`만 허용합니다. `open_flow()`는 계속 차단되며 `--manual-login`은 수동 로그인 준비 상태만 뜻합니다. 계정 페이지 이동·비밀번호 입력·CAPTCHA 처리·자동 로그인은 없습니다. 기본 로그인 판정은 `unknown`이며, 향후 승인된 읽기 전용 UI probe를 연결하기 위한 상태 인터페이스만 제공합니다.

쿠키·토큰·비밀번호를 추출하거나 `storage_state`, HAR, trace, 스크린샷으로 내보내지 않습니다. 다만 향후 실제 로그인 시 persistent profile에는 브라우저 자체가 인증정보를 저장할 수 있으므로 로그인·프로필 재사용은 별도 승인과 설계가 필요합니다. 현재 단계에서는 기존 로그인 프로필에 접근하지 않습니다. 브라우저 네트워크 설정은 OS 네트워크 격리를 대신하지 않습니다.

창을 닫으면 세션 상태를 closed로 반영합니다. CLI에서 Enter를 누르면 런타임과 잠금을 정리합니다. 실행·종료·상태 확인 오류는 원문 대신 고정 오류 코드로 반환하며, 종료 실패도 CLI 종료 코드 1입니다. 종료가 끝나지 않으면 핸들과 프로필 잠금을 보존해 재정리를 시도할 수 있습니다.

오프라인 세션 테스트: `python -B -m unittest discover -s tests -p test_browser_session.py -v`. 실제 브라우저 대신 가짜 런타임만 사용합니다. 전체 테스트의 FFmpeg 회귀 검증은 아래 기존 환경 설정을 따릅니다.

## local-mock 통합 실행기

`app.pipeline`은 기존 대본·프롬프트·Mock 이미지·Fake Flow·FFmpeg를 연결합니다. 개인 참조·외부 Provider·네트워크·유료 서비스는 연결하지 않으며 기본 출력은 무음입니다. 오디오는 명시한 `--audio-config`만 사용하고 실제 목소리를 찾거나 생성하지 않습니다. Mock 이미지는 비개인 기하학적 테스트 PNG이고, Fake Flow 다운로드는 JSON 메타데이터입니다. Fake 결과 JSON을 렌더러에 전달하지 않습니다.

Python 3.12+ 가상환경과 기존 FFmpeg/FFprobe가 필요합니다. 실행 파일이 PATH에 있으면 아래 명령을 그대로 사용할 수 있습니다. 없으면 run에 `--ffmpeg '기존 ffmpeg.exe 경로'`를 추가하거나 `SUNNY_FFMPEG` 환경변수로 지정합니다. 도구를 설치하거나 다운로드하지 않습니다.

```powershell
python -B -m app.pipeline run --topic "퇴근 후 작은 산책 습관" --duration 24 --mode local-mock --run-id walk_001
python -B -m app.pipeline resume --run-id walk_001
python -B -m app.pipeline status --run-id walk_001 --json
```

run-id는 소문자 영문으로 시작하는 1~64자의 영문 소문자·숫자·밑줄·하이픈입니다. 같은 run 명령을 다시 실행하면 기존 설정과 비교하고 검증된 완료 단계를 재실행하지 않습니다. 주제·길이·도구 경로·시뮬레이션 설정을 변경하려면 새 run-id를 사용합니다. resume은 저장한 설정을 사용합니다. status는 파일·잠금·상태를 생성하거나 변경하지 않는 조회이며 마지막 실행 상태와 최종 MP4 존재 여부를 표시합니다. 산출물 SHA256 검증은 run/resume에서 수행합니다. run/resume의 완료는 종료 코드 0, waiting/blocked/failed는 1입니다. status는 유효 상태 조회 시 0입니다. `--json`은 세 명령 모두 지원합니다.

단계는 plan → requests → images → flow → render → verify입니다. 전체 상태는 `jobs/pipeline/<run_id>/pipeline_state.json`, 단계별 불변 완료 영수증은 `receipts/`, 대본·요청·Mock 이미지는 같은 작업 폴더에 저장합니다. Flow 상태는 별도 공용 `jobs/pipeline/_flow/state/flow_state.json`, 가짜 backend는 `_flow/backend/`에 저장합니다. 최종 영상은 `output/pipeline/<run_id>/render-NNN/reel.mp4`, 결과 요약은 작업 폴더의 result.json에 저장합니다. Flow ledger 조회는 `python -B -m app.flow status --ledger jobs/pipeline/_flow/state/flow_state.json --all`입니다.

완료 단계는 입력 fingerprint·영수증·출력 SHA256이 모두 일치해야 재사용합니다. 파일·영수증이 누락되거나 바뀌면 덮어쓰기 없이 차단합니다. 상태 저장 실패 후에는 영수증으로 복구합니다. MP4만 생성된 경우 원본 대본 사본·ASS 자막·미디어 manifest를 대조하고 FFprobe 및 전체 디코딩으로 재검증한 뒤 채택합니다. MP4 없는 중간 렌더 폴더는 보존하고 새 번호를 사용합니다. 기존 출력 폴더와 기존 파일은 자동 삭제하지 않습니다.

OS 파일 잠금으로 같은 run의 동시 실행을 막고 잠금 파일은 남겨둡니다. 파일이 남아 있어도 OS 잠금이 풀리면 실행할 수 있습니다. 이미지 파이프라인의 `.generation.lock`이 남으면 `PIPELINE_IMAGE_LOCK_REQUIRES_REVIEW`로 차단하고 임의로 삭제하지 않습니다. 실패·차단 이유는 안전한 코드로 기록하며 Provider 예외 원문을 로그에 넣지 않습니다.

Windows에서 pipeline_state.json·flow_state.json 등 공용 원자 저장의 파일 교체가 일시적으로 거부되는 오류 5/32/33에 한해, 교체 1회당 최대 4번(대기 0.05/0.1/0.2초) 같은 임시 파일만 재시도합니다. ledger callback·생성·믹싱·Flow 실행은 재실행하지 않습니다. 계속 거부되면 오류를 반환하고 이전 상태 파일을 유지합니다. 그 외 파일 오류는 즉시 전파하며, 실패 코드에서 접근 거부·공유 위반·잠금 위반을 구분합니다.

Flow는 정확한 FakeFlowAdapter만 사용합니다. 명시적인 가짜 참조 marker 해시를 사용하고 실제 identity resolver는 호출하지 않습니다. 장면 입력이 같은 Flow 작업은 다른 run에서도 재사용합니다. 공용 ledger의 일일 한도는 출력 5개/가상 FLOW_CREDIT 10이며 fake-image-v1 단가는 2입니다. 실제 Flow 가격·잔액이 아닙니다. 제출 불명확·생성 중·다운로드 실패는 기존 operation을 조회/재사용합니다. 한 명령의 조회 횟수는 장면당 한 tick으로 제한합니다. 생성 실패는 자동 재시도하지 않습니다. 일일 한도·예산·진행 작업 때문에 차단된 경우에만 사용자가 resume을 실행하면 기존 정책을 다시 검사합니다. 한도를 올리거나 결제하지 않습니다.

시뮬레이션 옵션 `--fake-scenario`는 normal, delayed, unknown, needs_login, generation_failed, download_failed입니다. unknown은 waiting 상태를 유지하며 재생성하지 않습니다. needs_login도 실제 로그인 기능을 실행하지 않습니다. 이 CLI는 개인 참조·실제 Provider 옵션을 제공하지 않습니다. 기존 개별 렌더러의 오디오 기능은 유지됩니다.

상위 파이프라인에서도 기존 오디오 JSON을 선택적으로 지정할 수 있습니다. 다음은 사용법 예시이며 파일을 자동 생성하지 않습니다.

```powershell
python -B -m app.pipeline run --topic "퇴근 후 작은 산책 습관" --duration 24 --mode local-mock --run-id walk_audio_001 --audio-config jobs/audio_test/audio.json
python -B -m app.pipeline resume --run-id walk_audio_001
python -B -m app.pipeline status --run-id walk_audio_001 --json
```

`jobs/audio_test/audio.json` 예시(테스트 파일명):

```json
{
  "voice": "MOCK_voice.wav",
  "background_music": "MOCK_music.wav",
  "voice_volume": 1.0,
  "music_volume": 0.15,
  "music_fade_out_seconds": 2.0
}
```

음성만 또는 음악만 사용하려면 나머지 경로를 생략합니다. 경로는 오디오 설정 파일 폴더 기준이며 기존 editor/audio.py의 프로젝트 내부 경로·오디오 컨테이너 검증을 그대로 사용합니다. URL·외부·네트워크 경로와 위장 재생목록은 차단합니다. 설정을 지정하지 않은 기존 작업의 config·상태·영수증 구조와 fingerprint는 유지하며 자동 마이그레이션하지 않습니다.

오디오 지정 작업은 config.audio에 설정 파일 경로·원본 JSON SHA256·실효 음량/페이드 설정·입력별 경로/SHA256/길이를 저장하고 전체 입력 fingerprint에 포함합니다. 같은 run-id의 설정 또는 오디오가 바뀌면 기존 영상을 덮어쓰지 않고 차단하므로 새 run-id를 사용해야 합니다. 변경된 설정은 새 입력 파일을 읽기 전에 해시·경로부터 대조합니다. resume은 저장한 오디오 설정을 재검증하며 별도 --audio-config가 필요하지 않습니다. status는 저장된 입력·검증 snapshot을 읽기만 합니다.

최종 검증과 복구는 예상 오디오 스트림·AAC/48kHz/스테레오·영상과의 길이/시작 시각 차이 및 전체 A/V 디코딩을 검사합니다. pipeline_state.json의 audio_validation과 result.json에 검증 결과, audio_inputs/audio_settings/설정 해시를 기록합니다. 렌더 후 입력 검증을 통과한 MP4에만 audio_verified 영수증을 저장해 상태 저장 실패 후 재사용합니다. 입력이 변경된 렌더나 검증 완료 영수증을 저장하지 못한 MP4는 자동 채택하지 않습니다. 기존 결과는 보존합니다.

명시적 로컬 오디오의 실제/Mock 여부나 개인 자료 여부를 프로그램이 추정하지 않습니다. audio_input_origin은 explicit_local_unclassified로 기록하고, 오디오가 있을 때 personal_material_used는 미확정(null)입니다. 개발·테스트에서는 임시 사인파만 사용합니다. 오디오 원본·설정 파일은 읽기 전용으로 취급하며 음성 복제·외부 음성 서비스·자동 스케줄러는 구현하지 않습니다. 입력을 검사 사이에 바꿨다가 완전히 복원하는 동시 변경까지 보장하는 파일 잠금 기능은 없습니다.

상위 오디오 통합 검증(2026-12-03): 기존 198개 + 신규 17개, 전체 215개 통과(437.305초, skip 없음). 신규는 입력·fingerprint·복구·원자 저장 13개와 실제 CLI/FFmpeg 4개입니다. 임시 사인파로 음성만/음악만/혼합, 손상 입력, 완료 작업 중복 믹싱 방지와 MP4 게시 후 실패 복구를 검증했습니다. 전체 테스트의 네트워크 차단 감시기 호출 시도0회, 기존 JSON79개 SHA256 동일, 임시 JSON 잔여0개입니다. 기존 walk_001은 무음 completed 상태와 원래 MP4 SHA256을 유지했습니다. 테스트 파일은 정리했으며 위 오디오 경로는 사용 예시입니다. `SUNNY_TEST_FFMPEG`에 기존 실행 파일 경로를 설정하고 `python -B -m unittest discover -s tests -p "test_pipeline_audio*.py" -v`로 신규 테스트, `python -B -m unittest discover -s tests -v`로 전체 검증을 실행합니다.

검증(2026-12-03): 기존 177개 + 신규 21개, 전체 198개 통과(368.551초, skip 없음). 네트워크 차단 감시기 호출 시도 0회. 정상 실행, 완료 작업 재실행, 모든 단계 실패·완료 기록 손실 후 재개, MP4 상태 저장 실패 복구, 영수증·이미지·자막 변조, 동시 잠금, 기존 작업 재사용, 다음 날 예산 재검사를 확인했습니다. 기존 JSON 53개 SHA256은 모두 동일합니다. 실제 개인 자료는 사용하지 않았습니다.

정상 샘플은 `output/pipeline/walk_001/render-001/reel.mp4`입니다(24초, 1080x1920, H264/30fps/yuv420p, 무음, 전체 디코딩 통과). 같은 run 명령·resume·status를 실행한 뒤 새 작업·Flow·결과 파일 42개의 SHA256과 수정 시각이 모두 유지됐고, 단계별 시도도 1회로 유지됐습니다. 새 JSON 26개는 이 샘플 작업에만 생성됐습니다. 시뮬레이션 옵션은 새로운 fake operation에 적용되며, 같은 입력의 완료 작업이 이미 있으면 기존 결과를 재사용합니다.

신규 테스트: `python -B -m unittest discover -s tests -p "test_reel_pipeline*.py" -v`. 전체 테스트: `python -B -m unittest discover -s tests -v`. 실제 FFmpeg 회귀 테스트까지 실행하려면 `SUNNY_TEST_FFMPEG`에 기존 FFmpeg 실행 파일을 지정합니다. 테스트용 workspace/미디어는 임시 폴더에서 정리하고, 위 샘플은 사용자가 확인할 수 있도록 별도로 보존했습니다.

## 로컬 오디오 통합

`app.editor.script_reel`은 명시적으로 지정한 내레이션과 배경음악을 최종 자막 영상에 합성합니다. 실제 목소리를 찾거나 생성하지 않습니다. 기존 장면 영상의 원래 소리는 계속 제거하며, 지정한 외부 설정의 오디오만 사용합니다. 음성·음악을 모두 생략하면 기존 무음 렌더링을 유지합니다. 음악만 넣는 경우도 지원하며, 지정한 파일이 없거나 잘못됐으면 무음으로 대체하지 않고 중단합니다.

프로젝트 내부에 별도로 준비한 오디오 설정 JSON 예시입니다. 아래 경로는 사용법 예시이며 해당 음성·음악 파일은 제공하거나 자동 생성하지 않습니다.

```json
{
  "voice": "media/narration.wav",
  "background_music": "media/music.wav",
  "voice_volume": 1.0,
  "music_volume": 0.15,
  "music_fade_out_seconds": 2.0,
  "duration_tolerance_seconds": 0.1
}
```

`voice`, `background_music`는 선택값이며 생략하면 해당 입력을 사용하지 않습니다. 경로는 설정 JSON이 있는 폴더 기준이고, 설정 없이 CLI 경로를 지정하면 script.json 폴더 기준입니다. 프로젝트 내부 절대 경로도 지원합니다. URL·프로토콜·UNC·프로젝트 외부 경로(심볼릭 링크로 벗어나는 경로 포함)는 차단합니다. WAV/MP3/M4A/FLAC/OGG/OPUS/AAC/WMA를 지원하며 ffprobe로 실제 오디오 스트림과 양수 길이를 검사합니다. 원본은 읽기만 하며 복사·수정하지 않습니다.

확장자를 위장한 재생목록이 명시하지 않은 파일을 참조하지 못하도록 입력 검사와 렌더링 양쪽에 FFmpeg 컨테이너 허용 목록(wav/mp3/mov/flac/ogg/aac/asf)을 적용합니다. concat/HLS 등 참조 기반 오디오 입력은 허용하지 않습니다.

```powershell
python -B -m app.editor.script_reel --script jobs/my_job/script.json --audio-config jobs/my_job/audio.json
python -B -m app.editor.script_reel --script jobs/my_job/script.json --voice media/narration.wav
python -B -m app.editor.script_reel --script jobs/my_job/script.json --background-music media/music.wav
```

FFmpeg가 PATH에 없다면 기존 실행 파일을 `--ffmpeg`로 지정합니다. CLI의 `--voice`/`--background-music`는 설정 파일의 경로를 덮어쓰며, 설정 파일을 함께 사용하면 CLI 경로도 그 설정 폴더 기준입니다. Python에서도 `render_script(..., audio_config=Path(...), voice="...", background_music="...")`로 연결할 수 있습니다. 기존 JSON은 수정하지 않습니다.

믹싱은 48kHz 스테레오로 변환한 뒤 음성 기본 배율 1.0, 음악 0.15를 적용합니다. 배율은 0~4, 음악 페이드 시간은 0~300초(실제 영상 길이로 제한), 시간 오차는 0.001~0.1초 범위의 설정값입니다. 짧은 음성은 무음으로 채우고 긴 음성은 자릅니다. 음악은 반복해 영상 길이를 채우고 끝부분을 페이드아웃합니다(0이면 페이드 없음). 합산 뒤 리미터로 클리핑을 제한하고 AAC 192kbps로 저장합니다. 자동 음량 정규화·음성 인식·덕킹은 구현하지 않았으므로 원본 간 음량 차이가 크면 배율 조절이 필요합니다.

출력은 기존과 같은 새 output 작업 폴더의 reel.mp4이며 덮어쓰지 않습니다. ffprobe로 기존 H.264/1080x1920/30fps/yuv420p 규격에 더해 AAC/48kHz/스테레오, 영상·오디오별 길이·시작 시각·상호 길이 차이를 검사합니다. 전체 A/V 디코딩까지 성공해야 MP4를 게시합니다. validation.json에는 입력 오디오 SHA256·설정·검증 결과를 기록합니다. 무음 작업은 이전과 동일하게 오디오 스트림을 거부합니다. 실제 음성 복제·외부 음성 서비스·스케줄러는 연결하지 않았습니다.

검증(2026-12-02): 신규 오디오 14개 포함 전체 177개 테스트 통과(기존 163 + 신규 14, 292.916초, skip 없음). 실제 FFmpeg 사인파 테스트로 음성만/음악만/혼합/무음/길이 조절/페이드/잘못된 입력/위장 재생목록 차단 및 20초 자막 렌더러 연결을 검증했습니다. 모든 테스트 미디어는 임시 폴더에서 생성 후 정리하며 실제 개인 목소리를 사용하지 않습니다. 외부 네트워크 감시기 호출 시도 0회, 기존 JSON 53개 SHA256 동일. `SUNNY_TEST_FFMPEG`에 기존 실행 파일 경로를 설정한 후 `python -B -m unittest discover -s tests -v`로 전체 테스트를 실행할 수 있습니다.

## Flow 상태 조회 CLI (읽기 전용)

프로젝트 루트에서 다음 명령으로 기존 ledger를 조회합니다. 아래 `.venv` Python과 `-B`는 기존 가상환경 사용 및 바이트코드 캐시 기록 방지를 위한 것이며, 기본 명령 구조는 `python -m app.flow status`입니다.

```powershell
& '.venv/Scripts/python.exe' -B -m app.flow status
& '.venv/Scripts/python.exe' -B -m app.flow status --job-id demo_image
& '.venv/Scripts/python.exe' -B -m app.flow status --all
& '.venv/Scripts/python.exe' -B -m app.flow status --all --json
```

기본 경로는 기존 **데모** ledger인 `jobs/flow_local_demo/state/flow_state.json`입니다. 실제 Flow 계정 현황이 아닙니다. `--ledger`로 프로젝트 jobs 내부의 다른 기존 JSON ledger를 명시할 수 있으며 자동 탐색·합산하지 않습니다.

```powershell
& '.venv/Scripts/python.exe' -B -m app.flow status --ledger jobs/flow_recovery_demo/state/flow_state.json --all
& '.venv/Scripts/python.exe' -B -m app.flow status --all --page 2 --page-size 20
```

기본값과 `--all`은 전체 작업을 조회 대상으로 삼고 표/JSON은 페이지 단위로 표시합니다. 기본 페이지 크기는 20, 범위는 1~100입니다. 상태별 요약과 `submitted_unknown_job_ids`는 현재 페이지가 아닌 조회 대상 전체 기준입니다. `--all`과 `--job-id`는 함께 사용할 수 없습니다. 비어 있는 유효 ledger는 정상적인 작업 0개로 표시하지만 파일 자체가 없으면 오류입니다.

PowerShell에서 `python -B -m app.flow status --all --page 1 --page-size 2`를 한 줄로 실행하면 `페이지 크기 2`가 표시됩니다. CLI는 성공 종료 코드 0을 화면에 별도로 출력하지 않습니다. 2026-12-02 점검에서는 페이지 크기가 20으로 바뀌거나 별도 0이 출력되는 현상을 재현하지 못했습니다. 셸 입력 문제인지도 확정하지 않았습니다. 같은 현상이 반복되면 `.venv/Scripts/python.exe`를 명시해 실행하고, `--json`의 `page_size` 값 및 `Get-Command python`의 실행 파일 경로를 확인하세요. 단순 화면 줄바꿈만으로 인자 값이 바뀌지는 않습니다.

페이지네이션 재점검(2026-12-02): 크기 2·20·1 테스트 3개를 추가했습니다. status 테스트 18개, 전체 테스트 159개가 통과했습니다(303.130초, skip 없음). 네트워크 차단 감시기 호출 시도 0회이며 기존 JSON 53개의 SHA256이 유지됐습니다. 실행 코드 수정 없이 실제 모듈 프로세스의 JSON 페이지 크기·페이지 수·작업 순서와 표 출력을 검증했습니다.

출력은 작업 ID·상태·목적·서비스·제출 시각·마지막 상태 변경 시각·시도 횟수·다운로드 상태·예상액·소비 기록·미확정 예약을 포함합니다. 동일 상태의 반복 조회/상태 기록 시각인 `updated_at`과 실제 상태가 바뀐 `last_state_change_at`을 구분합니다. 시간은 ledger의 시간대 정보를 그대로 표시합니다. `submitted_unknown`은 별도 경고와 ID 목록으로 표시하며 재생성하지 않습니다.

현재 ledger에는 실제 서비스명이나 승인된 사용 목적이 별도로 저장되어 있지 않습니다. 서비스는 simulation=true에 근거한 `fake_flow`, 목적은 `settings.kind`에서 확인한 `image_generation`/`video_generation`으로 표시합니다. 승인 상태나 실제 서비스 호출을 의미하지 않습니다. 모든 금액은 가상 `FLOW_CREDIT` 기록이며 원화·달러 환산이나 외부 단가 조회를 하지 않습니다.

`estimated_credits`는 저장된 단가 snapshot의 출처·규격·계산값이 일치할 때만 표시하며 근거가 없으면 null/미확인입니다. `actual_credits`는 모든 시도의 소비액이 기록되어 있을 때만 합계를 표시하며, 일부 미기록이면 null/미확인입니다. 단가 근거가 없더라도 기록 금액은 `recorded_estimated_credits`, `recorded_actual_credits`로 별도 보존합니다. 미확인 값을 0으로 간주하지 않습니다. 예약이 실제로 없는 경우에는 `unconfirmed_reserved_credits: "0"`을 표시합니다. `budget_counted_credits`는 기존 엔진의 보수적인 예산 집계액이며 실제 소비액과 다를 수 있습니다.

조회는 `StateStore.read_snapshot()`으로 기존 JSON 하나를 읽고 기존 스키마를 검증합니다. 기존 쓰기용 read/잠금 경로를 사용하지 않아 ledger·상태·잠금·폴더·결과 파일을 생성하거나 변경하지 않습니다. 엔진이 원자 교체하는 전후 중 한 스냅샷을 보여주므로 실행 중 최신값과 순간 차이는 있을 수 있습니다. ledger 누락·손상·읽기 실패·존재하지 않는 ID·범위 밖 페이지는 명확한 오류와 종료 코드 1을 반환합니다. `--json`의 처리 오류도 stdout의 JSON error로 반환하며, 인자 사용법 오류는 argparse의 표준 오류/종료 코드 2를 사용합니다.

검증(2026-12-02): status 신규 테스트 15개와 기존 141개를 포함한 전체 156개가 통과했습니다(350.582초, skip 없음). 전체 실행의 외부 네트워크 감시기에서 호출 시도 0회를 확인했습니다. 기존 JSON 53개의 SHA256은 모두 동일했습니다. 신규 테스트는 조회 전후 ledger SHA256·수정 시각·파일 목록 유지와 잠금 파일 미생성을 포함합니다.

## Flow 로컬 자동화 엔진 (가짜 메타데이터 전용)

`app/flow/`는 실제 Google Flow에 접속하지 않는 상태·중복·예산·복구 엔진입니다. 브라우저/로그인/API/사진·음성 로딩/미디어 생성/결제/동의 변경 기능은 없습니다. 실제 어댑터 허용 스위치도 없습니다. 정확한 `FakeFlowAdapter` 타입만 실행하며 `contains_personal_media=True` 작업은 항상 차단합니다. 기존 ImageRequest를 해시로 변환할 수 있지만 이 변환은 보수적으로 개인 자료 작업으로 표시하여 현재 엔진에서는 실행을 차단합니다.

| 모듈 | 역할 |
|---|---|
| `models.py` | 해시 기반 TaskSpec, 생성 설정, 작업 상태·비용·시각·오류 기록 |
| `policy.py` | 검수/업로드 동의/생성 승인 분리, 서비스·목적·입력 범위, 단가·일일 한도 검사 |
| `state_store.py` | jobs 내부 JSON 원자 저장·OS 파일 잠금·중복 등록 방지·조회 |
| `adapter.py` | 향후 로그인/프로젝트/참조/이미지·영상/상태/다운로드 인터페이스 |
| `fake_adapter.py` | 영속 가짜 생성 영수증과 실패 시뮬레이션, JSON 메타데이터 다운로드 |
| `engine.py` | 한 번의 제한된 tick 실행과 중단·조회·복구·다운로드 재시도 |

상태는 `pending`, `ready`, `submitted`, `submitted_unknown`, `generating`, `completed`, `downloaded`, `reviewed`, `failed`, `needs_login`, `blocked`입니다. 성공 경로는 `pending → ready → submitted → completed → downloaded`이며 지연 시 `generating`을 거칩니다. 검수는 `StateStore.review(..., user_confirmed=True)`를 명시해야 합니다. `get(job_id)`, `list_failed()`(failed 상태), `list_unfinished()`(reviewed 외의 상태)로 조회합니다. 다운로드 실패는 `completed`와 오류 코드·기존 자산을 유지하므로 미완료 목록에서 확인할 수 있습니다.

중복 키는 프롬프트 해시·순서 있는 참조 해시·모델/종류/출력 수/해상도/비율/길이·프로젝트로 계산합니다. job_id·장면 번호·작업 날짜만 바꿔도 중복 입력은 다시 등록할 수 없습니다. 작업별 OS 잠금으로 동시 실행을 막고, 전역 ledger 잠금 안에서 일일 예산 검사와 비용 예약·submitted 저장을 함께 수행합니다. JSON은 임시 파일 쓰기/fsync 후 원자 교체합니다. 잠금 파일은 남아 있어도 OS 잠금은 프로세스 종료 시 풀립니다. 상태가 손상되면 새 내용으로 덮어쓰지 않고 중단합니다.

제출 전에 operation_key와 예약을 저장합니다. `submitted`, `generating`, `submitted_unknown` 복구에서는 기존 operation을 조회할 뿐 재생성하지 않습니다. 로그인 만료 중에도 미확정 제출은 진행 슬롯을 점유합니다. 생성 실패는 자동 재시도하지 않으며 `retry_failed=True`를 명시해도 새 시도는 권한·동시 작업·일일 한도·예산을 다시 검사합니다. `retry_blocked=True`는 차단 조건을 사용자가 해결한 후 재검사할 때 사용합니다. 미확정 상태를 이 옵션으로 재생성하지는 않습니다.

비용 단위는 `FLOW_CREDIT`의 **가짜 시뮬레이션**입니다. 데모 단가 `fake-image-v1: 2 credits`는 실제 Flow 가격이 아닙니다. 실제 계정 잔액이나 크레딧을 읽지 않습니다. 양수 단가·가격 출처·지원 규격이 명시되어야 하며, 미확인 모델/단가/길이/단위와 KRW/USD 환산은 차단합니다. 영상은 단가 기준에 따라 길이×출력 수를 반영합니다. 일일 개수는 출력 수 기준이며, 소비액+미확정 예약+신규 예상액을 합산합니다. 실패/불명확 작업의 예약을 자동 환불하지 않습니다. 회계 날짜는 실행 시각의 한국 날짜(UTC+9)이며 입력한 작업 날짜로 한도를 우회하지 못합니다.

`RunApproval`은 메모리상의 **synthetic_only 테스트 승인 snapshot**이며 실제 사용자의 Flow 업로드 동의가 아닙니다. 참조 검수·업로드 동의·생성 승인·서비스(`google_flow`)·목적(`reference_upload`, `image_generation`/`video_generation`)·철회·입력 fingerprint를 각각 검사합니다. 기본 승인 값은 모두 false입니다. 실제 사용자 동의 JSON과 참조 세트를 읽거나 변경하지 않으며, 가짜 승인으로 실제 자료나 브라우저를 실행할 수 없습니다.

중복·예산 집계 범위는 같은 StateStore의 ledger입니다. 데모 폴더들은 의도적으로 독립되어 있습니다. 실제 서비스 연결 전에는 계정별 공용 StateStore와 가격/한도 설정을 모든 실행기에서 강제해야 하며, 다른 기기의 Flow 소비액을 반영하는 작업도 필요합니다.

정상 데모(메타데이터만 생성):

```powershell
& '.venv/Scripts/python.exe' -B -m app.flow.engine --demo --directory jobs/flow_local_demo
```

다운로드 실패 후 기존 생성 작업을 재사용하는 데모:

```powershell
& '.venv/Scripts/python.exe' -B -m app.flow.engine --demo --directory jobs/flow_recovery_demo --scenario download_failed
& '.venv/Scripts/python.exe' -B -m app.flow.engine --demo --directory jobs/flow_recovery_demo --scenario normal
```

검증된 예시에서 `completed + DOWNLOAD_FAILED`가 다음 실행에 `downloaded`로 바뀌었으며 생성 시도는 계속 1회였습니다. 정상/복구 폴더에는 `state/flow_state.json`, `backend/fake_backend.json`, `state/downloads/demo_image.fake_artifact.json`과 잠금 파일만 있습니다. 다운로드 결과는 `not_media: true`인 JSON이며 이미지나 영상이 아닙니다. 같은 날짜의 같은 데모는 재개하고, 날짜 등 입력이 달라지면 새 폴더를 요구합니다.

지원 가짜 상황: `normal`, `delayed`, `needs_login`, `generation_failed`, `download_failed`, `unknown`; 테스트에서는 `crash_after_submit`도 제공합니다. `delayed`는 tick을 다시 호출해 기존 작업을 조회합니다. 실제 타이머·스케줄러·브라우저 재연결·공식 단가 수집·실제 동의 연계는 아직 구현하지 않았습니다. 장기간 운영을 위한 백업/보관 정책도 다음 단계 대상입니다.

2026-12-02 검증: **전체 141개 통과**(기존 110 + 신규 31, 실제 FFmpeg 회귀 포함, skip 없음). 네트워크/HTTP 차단 검사에서 시도 0회. 신규 테스트는 개인정보 없는 해시와 가짜 메타데이터만 사용합니다. 제출 후 종료·로그인 만료·다운로드 중단·병렬 예산·OS 프로세스 잠금 해제·손상 JSON·승인 및 미확인 비용 차단을 검증했습니다. 기존 동의·참조·작업 JSON 47개의 SHA256 유지, 실제 사진·음성 파일 접근과 실제 Flow 실행은 없었습니다. 기존 모듈과 기존 테스트는 수정하지 않았습니다.

## 실제 인물 참조의 오프라인 요청 조립

`app.image_generator.offline_requests`는 기존 Mock 생성 파이프라인과 분리된 요청 조립 전용 진입점입니다. `--provider gemini`도 선택 이름만 기록하며 Provider 생성/선택 함수나 `generate()`를 호출하지 않습니다. 이미지 생성·HTTP·API 키 조회·사진 전송·동의 변경을 하지 않습니다. 기존 `app.image_generator.pipeline`의 Mock 프롬프트와 생성 동작은 유지합니다.

`identity/reference_resolver.py`는 review 형식의 실제 사진만 검수 승인·선택 순서·등록 역할·SHA256·Git 제외를 확인합니다. `review_v002`의 `real_01=front`, `real_03=left_45`, `real_05=upper_body`, `real_07=full_body`를 순서대로 연결합니다. 미검수·AI·빈 참조·역할/순서 불일치·해시 불일치는 거절합니다. 파일은 SHA256 계산을 위해 읽을 뿐 이미지 payload를 로드하지 않으며 원본 경로도 요청/보고서에 넣지 않습니다. `validate_reference_request()`는 향후 Provider 연결 시 사용할 독립 재검증 지점입니다.

`ImageRequest`에는 `reference_roles`, `preserve_features`, `scene_changes`, `aspect_ratio` 선택 필드를 추가했습니다. 실제 인물 전용 `reference_prompt.py`는 얼굴 정체성·얼굴형·눈·눈썹·코·입·피부색·신체 비율을 유지하고 명시한 변경만 지시합니다. 기존 Mock 프롬프트는 바꾸지 않았습니다. 유지 항목은 일반적인 속성 이름이며 사진의 실제 외모를 추정한 값이 아닙니다.

`SceneChanges`의 변경 항목은 `clothing`, `background`, `location`, `pose`, `action`, `hairstyle`입니다. 미지정 값은 참조 사진 유지이며 행동만 기존 장면의 `video_description`을 기본값으로 사용합니다. 헤어 변경은 `--allow-hair-change`와 명시적 `hairstyle`이 함께 있어야 지시합니다. 피부색·얼굴 특징 변경 입력은 제공하지 않습니다. 서로 다른 참조 사진 간 의상/헤어 차이는 자동 판정하지 않으므로 모호하면 사용자가 기준을 지정해야 합니다.

```powershell
& '.venv/Scripts/python.exe' -B -m app.image_generator.offline_requests --script jobs/latest/script.json --subject-id sunny --reference-set-id review_v002 --consent-id consent_v001 --provider gemini --model gemini-3.1-flash-image --resolution 1K --changes jobs/offline_reference_check/scene_changes.json --output jobs/offline_reference_check/image_requests.json
```

위 변경 파일은 테스트용 예시이며 의상·장소에 대한 실제 사용자 선택으로 간주하지 않습니다. 1·2번 장면만 명시한 예시 변경을 적용하고 나머지 장면은 유지 정책을 사용합니다. `--changes`를 생략할 수도 있습니다. 변경 JSON은 `schema_version: 1`, `scenes: {"1": {"clothing": "...", "background": "..."}}` 구조입니다. 미등록 장면·알 수 없는 변경 필드는 거절합니다. 모델/해상도는 기존 로컬 계약의 1K/2K/4K를 검증하며 최신 서비스 지원을 조회하지 않습니다.

`--output`을 생략하면 JSON을 표준 출력으로 확인합니다. 지정하면 `jobs/` 아래 새 JSON만 허용하고 기존 파일은 덮어쓰지 않습니다. 보고서에는 참조 ID/역할/SHA256과 장면별 프롬프트·유지 항목·변경값·모델·해상도가 있으며 이미지 바이트·원본 경로·키는 없습니다. `mode: offline_reference_requests`, `images_generated: 0`, `transfer_authorized: false`, `external_execution_enabled: false`로 표시합니다. 생성 결과나 실제 전송 승인을 뜻하지 않습니다. `consent_v001`은 읽기만 하며 미승인 상태에서도 오프라인 요청 조립은 가능합니다.

현재는 외부 서비스용 바이트 준비, 실제 Provider 연결, 생성 결과 검수, 실제 비용 기록을 실행하지 않습니다. 향후 전송 직전에 동의·참조·해시·예산을 다시 검사하는 구현과 별도 승인이 필요합니다.

2026-12-02 검증: **전체 110개 통과**(기존 98 + 신규 12, 실제 FFmpeg 포함, skip 없음). 전체 실행에 소켓/연결/DNS/HTTP 차단을 적용하여 네트워크 시도 0회. 신규 오프라인 테스트 및 실제 review_v002 CLI 조립에서는 API 키 조회·이미지 생성 함수 시도도 모두 0회였습니다. 기존 Gemini 경계 테스트의 인증값은 가짜 fixture입니다. 기존 assets/jobs/output 94개 SHA256을 유지했으며 기존 테스트·Mock·렌더러 파일을 수정하지 않았습니다.

## Gemini 이미지 Provider (오프라인 구현·실행 차단)

`app/image_generator/gemini_provider.py`의 `GeminiImageProvider`는 기존 `BaseImageProvider`를 구현합니다. `select_provider("gemini")`로 선택할 수 있으나 기존 pipeline의 외부 Provider 차단이 유지됩니다. 직접 `generate()`를 호출해도 키 존재·동의·참조 선택·예산 검사 후 항상 `EXTERNAL_PROVIDER_EXECUTION_DISABLED`로 끝납니다. HTTP transport, SDK, 활성화 환경변수, 테스트용 전송 우회 모드는 없습니다. 실제 서비스 작동을 검증한 상태가 아닙니다.

`ImageRequest`의 추가 선택 필드는 `reference_image_ids`(tuple), `model`, `output_resolution`입니다. Gemini 요청은 기존 `subject_id`, `reference_set_id`, `consent_id`, `scene_id`, `prompt`와 함께 이 필드를 사용합니다. 기존 Mock 요청의 기본값과 출력 형식은 유지합니다. Gemini는 9:16의 `1K`(768×1376), `2K`(1536×2752), `4K`(3072×5504)를 지원하도록 제한했습니다. 최종 릴스 규격 1080×1920은 기존 FFmpeg 렌더러가 처리합니다.

`build_payload(request, {image_id: (mime, bytes)})`는 명시적으로 전달된 참조 바이트를 generateContent의 inlineData로 직렬화하는 순수 로컬 함수입니다. 파일을 찾아 읽거나 전송하지 않으며, 반환 payload를 로그·JSON 보고서에 기록하지 않아야 합니다. 지원 참조 MIME은 PNG/JPEG/WebP, 최대 14장·합계 16MiB의 로컬 제한입니다. 미래 전송 지점은 `generate()`의 마지막 차단 위치이며 `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`에 연결하기 전에 별도 구현과 승인이 필요합니다. 원본 사진 전송용 바이트 로딩은 이번 단계에서 구현하지 않았습니다.

`save_response()`는 제공된 가짜 generateContent 응답의 단일 PNG를 검증합니다. 8-bit RGB/RGBA non-interlaced, 크기·CRC·압축 데이터·안전 차단·응답 완료 상태를 확인하고 `jobs/` 아래 새 파일로 저장합니다. JPEG/그 외 PNG 형식은 변환하지 않고 거절합니다. 요청과 다른 크기, 여러 최종 이미지, 손상 데이터, 기존 파일 덮어쓰기도 거절합니다. HTTP 오류·429·408/504·TimeoutError는 비공개 응답 내용을 제외한 안전한 코드로 정규화합니다. 향후 transport도 반드시 timeout을 설정하고 실패를 이 경계로 전달해야 합니다. 현재 실제 timeout 실행 경로는 없습니다.

인증 환경변수는 `GEMINI_API_KEY`만 사용합니다. 키를 코드·보고서에 저장하거나 인스턴스에 보관하지 않습니다. 동의 서비스 ID는 `google_gemini`, 목적은 `reference_image_generation`입니다. 후보 등록만으로는 실행할 수 없으며 사용자 역할 지정·참조 선택·서비스/목적 승인·유효한 SHA256이 필요합니다. 현재 실제 동의는 계속 미승인이고 원본 10장은 그대로 보존합니다. 승인된 fixture에서도 최종 실행 차단을 테스트합니다.

견적은 `gemini_costs.py`에서 Decimal로 계산합니다. 2026-12-02 확인한 공식 Standard USD 단가는 다음과 같습니다.

| 모델 | 입력 / 100만 토큰 | 텍스트·사고 출력 / 100만 토큰 | 이미지 1K / 2K / 4K |
|---|---:|---:|---:|
| `gemini-3.1-flash-image` | $0.50 | $3 | $0.067 / $0.101 / $0.151 |
| `gemini-3-pro-image` | $2 | $12 | $0.134 / $0.134 / $0.240 |

계산식은 **장면별 입력 예상 토큰 × 입력 단가 + 텍스트/사고 출력 예약 토큰 × 출력 단가 + 이미지 1장 단가**입니다. 모든 장면 비용을 합쳐 작업 예산과 비교하고 초과하면 저장·실행을 거절합니다. 토큰 값은 사용자가 제공하는 예상량이며 참조 이미지 입력도 포함해야 합니다. 실제 과금 상한 보장이 아니며 세금·환율·도구·재시도 비용은 포함하지 않습니다. 도구와 자동 재시도는 구현하지 않았습니다. 미확인 모델/해상도·NaN·음수·중복 장면은 거절합니다. 실제 호출을 활성화하기 전 공식 단가와 토큰 산정 및 지출 통제를 다시 확인해야 합니다.

아래 명령은 **견적만 생성**하며 API 키·전송 동의가 필요하지 않습니다. 참조 ID의 실제 선택 및 동의를 확인한 결과가 아니라는 플래그를 보고서에 기록합니다. 현재 미지정 참조 역할이나 동의를 변경하지 않습니다. 기존 출력이 있으면 새 파일명을 지정하세요.

```powershell
& '.venv/Scripts/python.exe' -m app.image_generator.gemini_provider --script jobs/latest/script.json --subject-id sunny --reference-set-id identity_v001 --consent-id consent_v001 --reference-image-id real_01 --model gemini-3.1-flash-image --resolution 1K --budget-usd 1 --input-tokens-per-scene 1000 --output-text-tokens-per-scene 1000 --output jobs/gemini_offline_check/cost_estimate.json
```

1000/1000 토큰 예약 예시의 1K flash 장면당 예상액은 $0.070500, 5장면은 $0.352500입니다. 이는 사용량 측정값이 아닙니다. 보고서는 장면 ID·모델·참조 ID·단가·예상액을 저장하고 `actual_cost_usd: null`, `external_api_used: false`로 표시합니다. 원본 경로·사진·프롬프트·키는 저장하지 않습니다.

공식 자료: [generateContent 계약](https://ai.google.dev/api/generate-content), [이미지 생성 및 해상도](https://ai.google.dev/gemini-api/docs/image-generation), [Gemini 가격](https://ai.google.dev/gemini-api/docs/pricing). 실제 생성 서비스의 얼굴 일관성과 응답 형식은 아직 실측하지 않았습니다. 기존 Mock 프롬프트는 실제 얼굴 참조를 금지하므로 실제 인물용 프롬프트 정책도 향후 별도 승인 단계에서 바꿔야 합니다.

2026-12-02 검증: 기존 73개 + Gemini 14개, 총 **87개 통과**(FFmpeg 회귀 포함, skip 없음). 전체 테스트 실행에 소켓·연결·DNS 차단을 적용했고 네트워크 시도 0을 확인했습니다. 키 누락·미승인 동의·서비스 불일치·예산 초과·잘못된 응답·기존 파일 덮어쓰기 차단과 승인 후에도 외부 실행 중단을 검증했습니다. 기존 assets/jobs/output 90개 파일의 SHA256을 유지했습니다. 실제 Gemini 호출·사진 전송·유료 호출·패키지 설치는 없었습니다.

## 참조 사진 선정·검수 준비 (로컬 CLI)

`app/identity/review.py`의 `ReferenceReviewManager`는 등록된 실제 사진과 AI 이미지를 나누어 조회하고 불변 참조 세트를 저장합니다. 현재 `sunny/review_v001`을 준비했습니다. 실제 사진 8장은 모두 미검수·역할 미지정·선택 0장입니다. AI 2장은 별도 제외 표시이며 역할 지정·승인·선택이 불가능합니다. 원본과 기존 `identity_v001`, 미승인 동의는 유지합니다. 분류를 변경하는 명령은 없습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.identity.cli list-images --subject-id sunny --reference-set-id review_v001
& '.venv/Scripts/python.exe' -m app.identity.cli show-set --subject-id sunny --reference-set-id review_v001
```

목록은 이미지 ID, 저장 해상도, 바이트 용량, 등록/현재 SHA256, 무결성 상태, 검수 상태, 역할, 선택 순서를 표시합니다. 해상도는 JPEG/PNG 헤더의 픽셀 크기이며 EXIF 회전을 적용한 화면 크기가 아닙니다. 지원하지 않거나 읽을 수 없는 헤더는 `unknown_or_unreadable`로 표시하며 임의로 추정하지 않습니다. 해시 불일치는 목록에서 표시하고 새 세트 저장은 차단합니다. 파일 경로·EXIF·사진 바이트는 출력하지 않습니다. 실제 사진 확인은 로컬 탐색기에서 진행하고, 비공개 `assets/subjects/sunny/catalog.json`의 이미지 ID와 경로로 대응시킵니다. 사진 내용이나 역할은 자동 판정하지 않습니다.

검수 상태는 `unreviewed`(미검수), `approved`(승인), `excluded`(제외)입니다. 아래는 **사용자가 실제로 사진을 확인한 뒤에만 실행할 예시**이며 현재 사진에 적용하지 않았습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.identity.cli save-set --subject-id sunny --base-set review_v001 --new-set review_v002 --role real_01=front --role real_02=left_45 --review real_01=approved --review real_02=approved --user-confirmed --select real_02 --select real_01
```

`--role` 지원값은 `front`(정면), `left_45`, `right_45`, `upper_body`(상반신), `full_body`(전신), `other`(기타)이며 기존 `profile_left`, `profile_right`, `expression`도 유지합니다. `--select`를 지정한 순서가 `selected_image_ids` 배열에 저장됩니다. 승인 상태와 역할이 모두 있어야 선택할 수 있습니다. `--select` 생략 시 승인된 기존 선택만 상속하며 `--clear-selection`으로 선택을 비울 수 있습니다. `--review real_01=excluded --user-confirmed` 또는 `unreviewed`로 변경하면 상속 선택에서 제거합니다. 중복·미등록·AI 이미지 선택은 거절합니다.

리뷰 변경에는 명시적 `--user-confirmed`가 필요하며 승인·제외에는 시각과 `confirmation: user_confirmed`를 기록합니다. 이 플래그는 사용자가 직접 확인했다는 선언이며 사용자 인증 시스템은 아닙니다. 사진 검수 승인은 외부 전송 승인과 무관합니다. 동의 파일을 수정하지 않으며 Gemini와 모든 외부 전송 차단을 유지합니다.

새 세트에는 기존 schema_version 1과 함께 `review_schema_version: 1`, `version`, `parent_reference_set_id`, 이미지별 `reviews`를 기록합니다. 버전은 부모보다 1 증가하며 새 ID가 필수입니다. 분기 세트는 같은 버전 번호를 가질 수 있고 ID와 부모로 구분합니다. 기존 세트 덮어쓰기를 거절합니다. 이전 형식의 세트는 계속 읽을 수 있으며 검수 준비 버전으로 옮길 때 미검수로 처리합니다. 검수 세트의 역할 변경은 검수를 우회하지 않도록 기존 `set-role` 대신 `save-set --role`을 사용합니다.

목록 조회는 무결성 실패도 데이터로 표시하므로 자동화에서는 `integrity_valid`를 확인하거나 기존 `verify --subject-id sunny` 명령의 종료 코드를 사용하세요. 2026-12-02 전체 테스트 **98개 통과**(기존 87 + 신규 11, 실제 FFmpeg 포함, skip 없음), 소켓/연결/DNS 차단 검사에서 네트워크 시도 0회입니다. 기존 사진·세트·동의·JSON·MP4 등 91개 파일 SHA256 유지, 새 준비 세트만 추가했습니다. 설치·이미지 생성·API 호출·외부 전송·실제 사진 승인 없음.

## 기존 인물 등록·동의 구조

`app/identity/`는 사용자 확인 분류 목록으로 원본을 등록하고 SHA256·참조 역할·동의를 관리합니다. 현재 `sunny`는 실제 사진 8장과 AI 이미지 2장으로 등록했습니다. AI 이미지는 원래 위치에 보존하며 정체성 후보에서 제외합니다. 사진의 구도·외모를 자동 판정하지 않았으며 참조 역할은 모두 미지정, 선택 목록은 비어 있습니다.

비공개 데이터는 Git 제외된 `assets/subjects/sunny/`에 저장합니다.

| 파일 | 내용 |
|---|---|
| `import_manifest.json` | 사용자 확인 분류·원본 경로·등록 전 SHA256 |
| `catalog.json` | 이미지 ID, 실제/AI 구분, SHA256, 정체성 후보 여부 |
| `profile.json` | subject_id, 유지할 외모 항목, 변경 가능한 의상·배경·장소·포즈, 기본 헤어 변경 금지 |
| `reference_sets/identity_v001.json` | 실제 사진 후보 ID, 선택 목록, 사용자 지정 역할, catalog 해시 |
| `consents/consent_v001.json` | 승인 여부, 허용 서비스·목적, 승인 시각, 철회 상태 |
| `revocations/<consent_id>.json` | 철회 시 추가하는 기록 |

외모 항목은 유지 대상의 일반적인 필드 이름이며 실제 외모를 추정한 값이 아닙니다. 기존 메타데이터를 다른 내용으로 덮어쓰지 않습니다. 역할 변경에는 새 참조 세트 ID, 동의 변경에는 새 동의 ID를 사용합니다. 철회는 기존 동의를 보존하고 별도 기록을 추가합니다. 원본 사진은 읽기만 하며 파일 속성도 바꾸지 않습니다. 미분류 파일·SHA 불일치·Git 추적·ignore 누락은 거절합니다. `.gitignore`는 암호화나 접근 제어를 대신하지 않습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.identity.cli verify --subject-id sunny
# 사용자가 구도를 확인한 뒤에만 역할을 지정합니다. 아래 ID는 예시입니다.
& '.venv/Scripts/python.exe' -m app.identity.cli set-role --subject-id sunny --base-set identity_v001 --new-set identity_v002 --image-id real_01 --role front
& '.venv/Scripts/python.exe' -m app.identity.cli revoke --subject-id sunny --consent-id consent_v001
```

지원 역할은 `front`, `left_45`, `right_45`, `profile_left`, `profile_right`, `upper_body`, `full_body`, `expression`, `other`입니다. 역할은 파일명으로 추측하지 않습니다. 새 인물 등록은 비공개 manifest를 명시하여 `register --subject-id <id> --manifest <assets 내부 경로>`로 수행합니다. 현재 목록은 명시적으로 확인된 기존 10장만 포함합니다. 추가 파일은 사용자 분류 확인 후 새 인물/등록 구성을 준비해야 하며 자동 인식하지 않습니다.

현재 동의는 `approved: false`, 서비스·목적 빈 목록, `approved_at: null`, `revoked: false`입니다. `consent` 명령은 기본 미승인 기록을 만듭니다. 실제 승인을 기록하려면 명시적인 `--approve`, `--service`, `--purpose`, 시간대가 있는 `--approved-at`이 모두 필요합니다. 서비스·목적은 소문자 영문 ID를 사용합니다. 전송 권한 검사는 승인·서비스·목적·철회·선택된 실제 사진·원본 무결성을 검사합니다. **이번 단계는 승인 기록이 있어도 외부 실행을 항상 차단합니다.** Gemini 계약 어댑터는 추가했지만 네트워크 전송 코드는 없습니다. 인물 관리 모듈은 API 키를 읽거나 기록하지 않습니다.

`ImageRequest`에는 선택적 `subject_id`, `reference_set_id`, `consent_id`와 작업별 `allow_hair_change`(기본 false)를 추가했습니다. 기존 호출은 그대로 동작합니다. Mock에는 식별자만 전달하며 실제 사진 바이트·원본 경로·외모 값을 전달하지 않습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.image_generator.pipeline --script jobs/latest/script.json --provider mock --output-dir jobs/subject_mock_check --subject-id sunny --reference-set-id identity_v001 --consent-id consent_v001 --dry-run
```

`--allow-hair-change`를 명시한 작업만 헤어 변경 허용 정보를 기록합니다. 선택적 identity 메타데이터를 포함한 별도 결과 JSON도 기존 렌더러의 장면·image_path 구조를 유지합니다. 실제 인물 기반 이미지 생성은 아직 수행하지 않습니다. CLI는 상태·ID·개수만 출력하며 원본 파일명·사진·외모 정보를 로그에 출력하지 않습니다.

검증 명령은 `& '.venv/Scripts/python.exe' -m unittest discover -s tests -v`입니다. 실제 FFmpeg 회귀 검사까지 실행하려면 기존 안내처럼 `SUNNY_TEST_FFMPEG`를 설정합니다. 인물 관리 테스트는 개인정보 없는 임시 파일만 사용합니다.

2026-12-02 검증: 기존 56개 + 인물 관리 17개, 총 **73개 통과**(실제 FFmpeg 검사 포함, 건너뜀 없음). 원본 10장 무결성 확인, 실제 등록 ID의 Mock dry-run 성공, 기존 assets/jobs/output 파일 85개의 SHA256 유지 및 assets Git 미추적을 확인했습니다. 동의 부재·미승인·범위 불일치·철회·원본 변경 차단과 AI 참조 제외를 테스트했습니다.

## 개발 환경 점검 기록

2026-12-01 점검 기준입니다. 환경 변경 후 다시 확인해야 합니다.

| 도구 | 점검 결과 | 남은 작업 |
|---|---|---|
| Python | 기본 명령 3.11.4 / 프로젝트 `.venv` 3.12.13 실행 성공 | 프로젝트 실행에는 `.venv/Scripts/python.exe` 사용 |
| uv | 기존 기록 0.11.1 / 이번 점검은 명령 경로만 확인 | 이번 점검에서 uv 실행·설치·다운로드 없음 |
| FFmpeg | PATH에서는 찾지 못함 / 기존 WinGet 설치의 FFmpeg·ffprobe 9.1 실행 성공 | 절대 경로로 실행 가능, PATH 변경 없음 |
| Git | 기존 `.git` 확인, `git status --short` 실행 성공 | 이번 점검에서 초기화·스테이징·커밋 없음 |

`py -0p`는 Python 3.11과 uv가 관리하는 CPython 3.12.13을 모두 표시했습니다. 기본 `python --version`은 3.11.4이므로 프로젝트 가상환경의 실행 파일을 명시해야 합니다.

프로그램은 사용자 승인 없이 설치하지 않습니다. 아래 실행 방법은 기존 Python과 FFmpeg만 사용하며 의존성 설치·다운로드가 없습니다.

## 릴스 대본과 장면 구성 생성

프로젝트 루트의 PowerShell에서 실행합니다. Python 표준 라이브러리만 사용하며 FFmpeg와 API 키가 필요하지 않습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.planner.reel_plan --topic '아침 챙겨 먹기' --duration 24
```

결과는 `jobs/latest/script.json`입니다. 기존 JSON은 덮어쓰지 않습니다. 위 경로에는 검증한 샘플이 이미 있으므로 추가 생성은 `--output jobs/morning-02/script.json`처럼 새 경로를 지정하세요. `--output`은 프로젝트 `jobs/` 내부의 JSON만 허용합니다. 경로에 공백이 있으면 따옴표로 감싸세요.

주제는 공백 정리 후 1~40자이며, 길이는 기본 24초이고 정수 20~30초를 지원합니다. 후킹 → 공감 → 정보 → 실천 방법 → CTA의 5장면으로 구성하며 첫 후킹은 0~3초입니다. 기본 24초의 구간은 0~3, 3~7, 7~13, 13~20, 20~24초입니다. 시간은 대본상의 계획값(`timing_basis: planned_not_measured`)으로, 실제 발화나 생성 영상을 측정한 값은 아닙니다.

JSON 형식은 `schema_version: 1`이며 다음 정보를 포함합니다.

- 콘텐츠: `account`, `language`, `topic`, `title`, `hook`, `full_script`, `caption`, `hashtags`.
- 생성 방식: `provider`, `mode: mock`, `external_api_used: false`, `template_key`, `requires_review: true`.
- 영상 규격: `duration_seconds`, `video_settings`(1080×1920, 9:16, 30fps, H.264/yuv420p, 하단 자막).
- 장면별 `id`, `role`, `start_seconds`, `end_seconds`, `duration_seconds`, `narration`, `subtitle`, `video_description`, `video_prompt`.
- 장면별 선택 항목 `image_path` 또는 `video_path`: 실제 로컬 미디어 참조. 두 항목을 동시에 지정하지 않습니다. 경로의 존재·확장자·범위는 렌더러에서 검증합니다.

현재는 키워드로 아침·움직임·물·수면 템플릿을 선택하며, 그 외 주제는 일반 작은 습관 템플릿을 사용합니다. 같은 계열 주제는 대본이 같을 수 있으며, 자유로운 의미 이해나 최신 정보 검색은 하지 않습니다. 입력 주제는 제목과 캡션에 반영하며 일반 템플릿에서는 실천 대사와 영상 설명에도 넣습니다. Mock 초안이므로 게시 전 주제 적합성과 표현을 직접 검토하세요. 템플릿 자체에는 효과 보장이나 감량 수치를 넣지 않지만, 사용자가 입력한 주제의 사실성·의학적 타당성을 판정하는 기능은 없습니다.

`app/script_writer/providers.py`의 `ScriptProvider.generate(topic) -> ScriptDraft`를 `mock_provider.py`가 구현합니다. 기획 함수 `create_plan()`에 Provider를 주입할 수 있지만 현재는 `mode == mock`만 허용하며 API 모드는 호출 전에 거절합니다. 실제 GPT SDK·인증·네트워크 연결은 구현하지 않았습니다. 향후 API 연결은 별도 승인 범위에서 추가해야 합니다.

장면 데이터와 영상 규격은 FFmpeg 연결에 사용할 수 있도록 분리했습니다. 대본 생성 기능 자체는 영상 모듈을 import하거나 FFmpeg를 실행하지 않습니다. 별도 `app.editor.script_reel` 명령이 저장된 JSON을 읽어 렌더링합니다. 장면 프롬프트는 텍스트로 보존하며 외부 서비스에 전송하지 않습니다.

2026-12-01 실제 CLI 검증: `아침 챙겨 먹기` 주제로 24초·5장면 JSON을 생성하고 UTF-8으로 다시 읽어 확인했습니다. 기존 `output/test_reel.mp4`, 영상 모듈, 기존 테스트 파일의 SHA256은 작업 전후 동일합니다. 전체 테스트 명령은 아래와 같습니다.

```powershell
& '.venv/Scripts/python.exe' -m unittest discover -s tests -v
```

대본 테스트 14개는 20~30초 타임라인, 주제 입력 검증, 템플릿 선택과 한국어 조사 처리, 일반 주제의 대사·장면 반영, Provider 교체와 API 거절, 필수 장면 필드·대본 일관성, 한글 JSON 저장, 기존 파일·출력 경로 보호를 검증합니다. 기존 영상 테스트 8개도 계속 통과합니다.

## 장면 이미지 생성 파이프라인 (현재 Mock 전용)

이 기능은 이미지 생성 단계를 검증하기 위한 **오프라인 Mock**입니다. 생성 PNG는 인물이 없는 기하학적 실내 소품 도식이며, 실제 AI가 장면 프롬프트를 이해해 만든 사진이 아닙니다. 실제 얼굴·음성을 합성하지 않고 기존 개인 이미지도 읽지 않습니다. 이미지 픽셀에는 글자·로고·워터마크를 넣지 않으며, Mock 여부는 PNG 메타데이터·생성 보고서·결과 JSON에 명시합니다.

프로젝트 루트의 PowerShell에서 실행합니다.

```powershell
& '.venv/Scripts/python.exe' -m app.image_generator.pipeline --script 'jobs/latest/script.json' --provider mock --output-dir 'jobs/image_pipeline_mock'
```

`--output-dir`을 생략하면 `jobs/<입력폴더명>-images-<입력 SHA256 앞 8자>/`를 사용합니다. 출력은 원본 JSON 폴더와 다른 `jobs/` 내부 폴더여야 합니다. `jobs/image_pipeline_mock`에는 검증한 결과가 이미 있으며 같은 입력으로 다시 실행하면 성공 이미지를 재사용합니다. 다른 입력·프롬프트·Provider 설정에는 새 출력 폴더를 지정하세요.

```text
jobs/image_pipeline_mock/
├── source_script.json          # 원본 바이트 사본, 원본 직접 수정 없음
├── image_prompts.json          # 공통 스타일 및 장면별 구조화 프롬프트
├── images/scene_01.png ... scene_05.png
├── generation_report.json      # 현재 장면별 상태와 실패 원인 코드
├── reports/attempt_001.json ... # 시도별 불변 기록
└── script.generated.json       # 모든 장면 성공 후에만 생성
```

PNG는 540×960(9:16) RGB이며 기존 렌더러에서 1080×1920으로 맞춥니다. 프롬프트에는 핵심 메시지, 공통 가상 인물 설정, 행동, 장소, 시간대, 카메라 구도, 조명, 분위기와 9:16·하단 자막 여백·이미지 내 글자 금지를 넣습니다. 현재 분석은 키워드/템플릿 기반이고 모든 장면에 같은 스타일·의상 설명을 사용합니다. 실제 이미지 서비스의 장면 이해·인물 일관성·품질을 보장하는 구현은 아닙니다.

`BaseImageProvider.generate(ImageRequest, output_path)`는 임시 PNG 생성만 담당합니다. 파이프라인은 PNG 크기·RGB 형식·CRC·압축 픽셀 데이터를 확인한 후 덮어쓰기 없이 최종 이미지 경로에 게시합니다. 원본 대본의 기존 image_path/video_path는 원본 사본에 남기고 별도 결과 JSON에서 새 `images/scene_XX.png`로 연결합니다. 결과 JSON은 기존 대본 검증과 미디어 경로 검증 후, 렌더러의 입력 함수로 다시 읽어 확인합니다. 기존 planner/editor는 수정하지 않았습니다.

### 실패 장면 재실행과 미리 보기

```powershell
& '.venv/Scripts/python.exe' -m app.image_generator.pipeline --script 'jobs/latest/script.json' --provider mock --output-dir 'jobs/image_pipeline_mock' --only-failed
& '.venv/Scripts/python.exe' -m app.image_generator.pipeline --script 'jobs/latest/script.json' --provider mock --output-dir 'jobs/image_preview' --dry-run
```

- 기본 재실행은 보고서의 성공 이미지가 그대로 존재하고 SHA256이 일치하면 건너뜁니다. 실패·미처리 장면을 실행합니다.
- `--only-failed`는 같은 입력의 기존 보고서가 있어야 하며 실패 장면만 호출합니다. 실패가 없으면 이미지 생성 없이 성공 결과를 재사용합니다. 중단으로 미처리(pending) 장면이 남았다면 이 옵션 없이 재실행하세요.
- 실패는 장면 번호, 상태, 안전한 원인 코드로 저장하고 CLI에도 안내합니다. Provider 예외 원문이나 응답 본문은 저장하지 않습니다. 모든 장면이 성공하기 전에는 완성 결과 JSON을 게시하지 않습니다.
- `--dry-run`은 프롬프트를 콘솔로 출력하며 폴더·이미지·보고서를 쓰거나 Provider를 호출하지 않습니다.
- 임의의 기존 파일이 있는 출력 폴더, 변경·삭제된 성공 이미지, 손상된 상태나 변경된 입력은 덮어쓰지 않고 중단합니다. 새 출력 폴더를 사용하세요. 생성 실패의 임시 PNG는 정리하고 성공 이미지는 유지합니다.
- 실행 잠금 `.generation.lock`이 있으면 동시 실행을 거절합니다. 비정상 종료 후 잠금이 남았다면 실행 중인 프로세스가 없는지 확인하고 새 폴더를 사용하거나 작업 상태를 수동 점검해야 합니다. 자동으로 잠금을 제거하지 않습니다.

### 기존 렌더러에 연결

이미지 생성 후 아래처럼 결과 JSON을 기존 렌더러에 전달합니다. 자동 렌더 호출은 이미지 CLI에 추가하지 않았습니다.

```powershell
& '.venv/Scripts/python.exe' -m app.editor.script_reel --script 'jobs/image_pipeline_mock/script.generated.json' --ffmpeg $ffmpegPath --job-dir 'output/image-pipeline-mock'
```

`$ffmpegPath`는 아래 영상 제작 절의 설치 경로를 사용합니다. 기존 작업 폴더는 덮어쓰지 않으므로 추가 렌더링은 새 `--job-dir`을 사용하거나 해당 옵션을 생략하세요.

### 환경변수와 실제 서비스 연결 지점

`--provider`가 없으면 환경변수 `SUNNY_IMAGE_PROVIDER`를 읽고, 그것도 없으면 `mock`을 사용합니다. 현재 CLI와 라이브러리는 mock만 허용하며 네트워크 Provider는 호출 전에 거절합니다. 실제 API 키를 읽는 코드, SDK, 외부 호출, 자동 유료 대체 경로는 없습니다. 현재 키를 설정할 필요가 없습니다.

실제 서비스 연결은 별도 승인 단계에서 서비스의 공식 API·이용 조건·지원 해상도·비용을 확인한 뒤 진행해야 합니다. 새 BaseImageProvider 어댑터와 Provider 선택 지점, 환경변수 인증, 타임아웃·호출 한도·안전한 재시도·비밀정보를 포함하지 않는 오류 매핑을 추가해야 합니다. 키는 해당 어댑터가 환경변수에서 읽고 코드·프롬프트·JSON·로그에 쓰지 않아야 합니다. 이번 구현에서 실제 서비스 호출 가능성이나 비용을 검증한 것은 아닙니다.

### 이미지 파이프라인 검증 결과 (2026-12-02)

- 실제 CLI로 `jobs/image_pipeline_mock/images/scene_01.png`부터 `scene_05.png`까지 540×960 Mock PNG 5장을 생성했습니다.
- 결과 대본: `jobs/image_pipeline_mock/script.generated.json`. 프롬프트와 현재/시도별 보고서도 같은 작업 폴더에 있습니다. 재실행은 새 이미지 0장, 기존 이미지 5장 재사용으로 완료됐습니다.
- dry-run CLI는 프롬프트 5개만 출력하고 지정한 출력 폴더를 생성하지 않았습니다.
- 실패 주입 테스트에서 장면 3만 실패 기록 후 재시도됐고 다른 성공 이미지는 유지됐습니다. 임의의 이미지 덮어쓰기·성공 이미지 변경·보고서의 장면 이미지 경로 변경도 거절하는 테스트를 통과했습니다.
- 총 56개(기존 42 + 신규 14) 테스트가 통과했습니다. 실제 FFmpeg 회귀 2개도 `SUNNY_TEST_FFMPEG`를 지정하여 실행했습니다.
- 변경하지 않은 기존 렌더러로 `output/image-pipeline-mock/reel.mp4`를 생성했습니다. 24초·1080×1920·30fps·H.264/yuv420p, ffprobe와 전체 디코딩 검사를 통과했고 `scenes.png`에서 Mock 이미지와 한국어 자막을 확인했습니다.
- 작업 전 존재하던 이미지·JSON·MP4 60개의 SHA256은 모두 유지됐습니다. 원본 대본·개인 이미지·기존 결과물 보호를 확인했습니다.

## script.json으로 영상 제작

프로젝트 루트의 PowerShell에서 미디어 경로를 지정한 JSON을 렌더링합니다. 아래 `jobs/my-reel/script.json`은 사용자가 준비할 작업 파일의 예시입니다.

```powershell
$ffmpegPath = 'C:\Users\user\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg.Shared_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build-shared\bin\ffmpeg.exe'
& '.venv/Scripts/python.exe' -m app.editor.script_reel --script 'jobs/my-reel/script.json' --ffmpeg $ffmpegPath
```

기본 작업 폴더는 `output/<입력폴더>-<JSON이름>-<SHA256 앞 8자>-<고유 ID>/`입니다. `--job-dir output/my-new-job`으로 새 폴더를 지정할 수도 있습니다. 이미 존재하는 작업 폴더는 빈 폴더라도 사용하지 않으며, 기존 파일을 삭제하거나 덮어쓰지 않습니다. 입력은 프로젝트 `jobs/` 안의 Mock JSON, 출력은 프로젝트 `output/` 안으로 제한합니다.

작업 폴더에는 다음을 보관합니다.

- `script.json`: 읽은 입력의 원본 바이트 사본. 원본은 수정하지 않습니다.
- `subtitles.ass`: JSON의 `subtitle`, `start_seconds`, `end_seconds`로 만든 자막. 기존 맑은 고딕·하단 배치·여백을 유지하며 긴 한글은 자동 줄바꿈합니다. ASS 제어 문법으로 해석될 수 있는 역슬래시와 중괄호는 전각 문자로 표시합니다.
- `reel.mp4`: 1080×1920·30fps·H.264/yuv420p의 무음 영상. 상단 Mock 표시는 대본이 템플릿 초안이라는 의미이며, 실제 사용한 소스 종류는 보고서에 기록합니다.
- `media_manifest.json`: 원본 JSON의 위치, 상대 경로 기준, 장면별 원본 미디어의 절대 경로·SHA256·종류. 이미지/영상 원본을 작업 폴더로 복사하지 않습니다.
- `validation.json`: 입력 경로·SHA256, 계획/실제 길이, 영상 규격, 실제 사용한 장면별 미디어와 전체 디코딩 성공 여부. `media_mode: local_sources`는 로컬 소스 사용, `color_fallback`은 명시적으로 허용한 이전 배경 테스트입니다.

planner의 기존 JSON 검증을 통과한 후 각 장면의 시간을 그대로 사용합니다. 명시한 로컬 이미지·영상을 읽어서 합성하며, 설명과 프롬프트만으로 새로운 영상·얼굴·음성을 생성하지 않습니다. 원본 영상의 오디오는 사용하지 않습니다.

### 이미지와 영상 파일을 넣는 위치

작업별 원본을 `jobs/my-reel/media/`에 직접 준비하고, 대본을 `jobs/my-reel/script.json`에 저장하는 방식을 권장합니다. 기존 `jobs/latest/script.json`을 수정하는 대신 새 작업 JSON을 만드세요. 공통 자료는 `assets/media/` 같은 프로젝트 내부 폴더에 두어도 됩니다. 프로그램은 원본 파일을 이동·복사·수정하지 않습니다.

아래는 **기존 scenes 항목에 추가할 필드의 예시**입니다. 나머지 필수 대본 필드와 5개 장면·시간 구성은 유지해야 합니다.

```json
{
  "id": 1,
  "image_path": "media/scene_01.jpg"
}
```

```json
{
  "id": 2,
  "video_path": "media/walk.mp4"
}
```

상대 경로는 명령을 실행한 폴더가 아니라 **입력 JSON이 있는 폴더**를 기준으로 해석합니다. `jobs/my-reel/script.json`의 `media/scene_01.jpg`는 `jobs/my-reel/media/scene_01.jpg`를 가리킵니다. 같은 이미지를 여러 장면에 지정할 수 있습니다. 프로젝트 내부 절대 경로는 `D:/dev/AI/Sunny-AI-Reels/assets/media/photo.jpg`처럼 슬래시로 쓰면 JSON에서 역슬래시를 이중 입력할 필요가 없습니다. URL·네트워크 경로·프로젝트 외부 파일은 거절합니다.

이미지는 JPG/JPEG·PNG·WebP·BMP·PPM, 영상은 MP4·MOV·M4V·MKV·WebM·AVI를 지원합니다. 이미지와 영상을 종횡비 유지 확대 후 중앙 크롭해 1080×1920에 맞춥니다. 이미지는 장면 시간 내내 정지 상태로 유지하며, 영상은 시작부터 재생해 길면 자르고 짧으면 반복합니다. 파노라마·가로 사진은 좌우가 잘릴 수 있으므로 중요한 피사체를 중앙에 두세요. 맑은 고딕 자막은 기존 위치·크기·외곽선을 유지해 미디어 위에 표시됩니다.

미디어가 없으면 누락된 모든 장면 번호와 기대 경로를 출력한 뒤 작업 폴더를 만들기 전에 중단합니다. 기존 배경색 기능이 필요한 경우에만 아래처럼 명시하세요. 누락 파일이 있어도 경고는 계속 표시합니다.

```powershell
& '.venv/Scripts/python.exe' -m app.editor.script_reel --script 'jobs/latest/script.json' --ffmpeg $ffmpegPath --allow-color-fallback
```

`--allow-color-fallback`은 누락 장면만 기존 배경색으로 처리합니다. 잘못된 확장자·외부 경로·image_path와 video_path의 중복 지정은 이 옵션으로 무시할 수 없습니다.

### 미디어 기능 검증 결과 (2026-12-02)

개인 사진은 사용하지 않았습니다. `jobs/media_verified/media/`의 `TEST_PATTERN_*.ppm`은 기하학적 테스트 이미지이며, `TEST_VIDEO_2_SECONDS.mp4`는 FFmpeg 테스트 패턴입니다. 실제 사용자 자료처럼 표시하지 않습니다.

- `output/media_verified-single-image/reel.mp4`: 이미지 1장을 5개 장면에서 재사용. 장면별 자막과 이미지 유지 확인.
- `output/media_verified-three-images/reel.mp4`: 서로 다른 이미지 3장을 5개 장면에 순서대로 배치. 이미지 전환과 ASS 자막의 동시 표시 확인.
- `output/media_verified-video-mixed/reel.mp4`: 첫 장면은 2초 영상을 3초까지 반복하고 나머지는 이미지 사용. 반복과 자막 합성 확인.
- 세 결과 모두 24초·1080×1920·30fps·H.264/yuv420p, ffprobe 및 전체 디코딩 통과. 각 폴더의 `scenes.png`로 중앙 크롭과 한글 자막을 육안 확인했습니다.
- `jobs/media_verified/integration_results.json`에 픽셀 검사·원본 SHA256 기록이 있습니다. 원본 테스트 이미지/영상은 변경하지 않았고 출력 폴더에 복사하지 않았습니다.
- 기존 `output/test_reel.mp4`, `output/latest-script-9bd69489/reel.mp4`, `jobs/latest/script.json`은 기존 SHA256을 유지했습니다. 명시적 배경 호환 테스트는 `output/media-color-compat/`에 별도로 저장했습니다.

기본 테스트는 외부 도구 없는 40개를 실행하며 아래 실제 FFmpeg 테스트 2개는 환경변수를 지정하지 않으면 건너뜁니다. 전체 42개를 검증한 명령은 다음과 같습니다.

```powershell
$env:SUNNY_TEST_FFMPEG = $ffmpegPath
& '.venv/Scripts/python.exe' -m unittest discover -s tests -v
```

실제 회귀 테스트는 영상 2초·무음 오디오 8초인 파일도 영상 길이를 기준으로 반복하는지와, `%02d`가 포함된 파일명을 문자 그대로 처리하는지 확인합니다. 긴 오디오 때문에 정지하지 않도록 원본을 먼저 무음 파생 클립으로 정규화한 후 반복합니다.

기하학적 테스트 이미지와 샘플 대본을 만들어 전체 렌더링을 재검증하려면 아래 명령을 사용하세요. 새 이름마다 프로젝트 안에 테스트 자료와 출력 폴더를 만들며 기존 폴더는 거절합니다.

```powershell
& '.venv/Scripts/python.exe' tests/run_media_integration.py --ffmpeg $ffmpegPath --name media_check_02
```

ffprobe로 계획 길이 ±0.1초, 해상도, 코덱, 픽셀 형식, 30fps 및 오디오 스트림 부재를 확인하고 FFmpeg로 전체 프레임을 디코딩한 뒤 MP4를 게시합니다. 검증 실패 시 성공 MP4를 게시하지 않습니다. 실패한 새 작업 폴더에는 진단용 입력·자막이 남을 수 있으며, 재시도에는 새 폴더를 사용합니다. 도구 실행 제한은 각 호출당 180초이고 자동 설치·외부 호출은 없습니다.

`local_reel.validate_probe()`에는 기본값 15초를 유지하는 `expected_duration` 인자만 확장했습니다. 기존 15초 CLI와 planner 코드, 기존 대본·영상 파일은 유지합니다.

이전 배경 모드 단계의 2026-12-01 결과는 `output/latest-script-9bd69489/reel.mp4`입니다. 당시 입력은 미디어 없는 `jobs/latest/script.json`이었습니다. 현재 같은 배경 테스트를 하려면 `--allow-color-fallback`을 지정해야 합니다. 이 폴더는 이미 존재하므로 재실행할 때는 `--job-dir`을 생략하거나 새 경로를 지정하세요.

- 기존 샘플 JSON의 계획값 24초와 실제 영상 24.000초가 일치했습니다. 1080×1920·30/1fps·h264·yuv420p, 무음, 파일 크기 124,248바이트입니다.
- FFmpeg 전체 디코딩 검사를 통과했습니다. `scenes.png`의 5장면과 `boundaries.png`의 경계 전후 이미지에서 한글 자막·하단 배치·배경 전환을 확인했습니다.
- 30fps 기준 프레임 89→90, 209→210, 389→390, 599→600에서 배경색이 바뀌는 것을 픽셀로 검사했습니다. 이는 JSON의 3·7·13·20초 전환과 일치합니다.
- 기존 22개 + 연결 테스트 10개, 총 32개가 통과했습니다. 기존 15초 MP4, 입력 JSON, planner, 기존 두 테스트 파일은 SHA256이 작업 전과 같습니다. 입력 사본은 원본 JSON과 바이트 단위로 일치합니다.

## 로컬 샘플 영상 실행

프로젝트 루트의 PowerShell에서 실행합니다. FFmpeg가 PATH에 없어 현재 PC에서 확인한 절대 경로를 지정합니다. ffprobe는 같은 폴더에서 찾습니다.

```powershell
Set-Location 'D:\dev\AI\Sunny-AI-Reels'
$ffmpegPath = 'C:\Users\user\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg.Shared_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build-shared\bin\ffmpeg.exe'
& '.venv/Scripts/python.exe' -m app.editor.local_reel --ffmpeg $ffmpegPath
```

기본 결과는 `output/test_reel.mp4`입니다. 기존 파일이 있으면 덮어쓰지 않고 종료 코드 1로 끝납니다. 재실행할 때는 `--output output/test_reel_2.mp4`처럼 새 경로를 지정합니다. 출력은 프로젝트 `output/` 내부의 MP4로 제한합니다.

한국어 글꼴 기본값은 `C:/Windows/Fonts/malgun.ttf`(맑은 고딕)입니다. `--font`로 사용할 한국어 글꼴 파일을 명시할 수 있으며, ASS 스타일의 글꼴 이름은 Malgun Gothic입니다. 다른 글꼴을 사용할 때는 스타일 이름도 맞춰야 합니다. `--ffprobe`로 별도 실행 경로를 지정할 수 있습니다. 도구나 글꼴이 없으면 오류로 종료하며 자동 설치하지 않습니다.

이 샘플은 15초·1080×1920·30fps·H.264·yuv420p이며 음성과 음악이 없습니다. 상단에 Mock 표시가 있고, 아래 자막을 각각 7.5초씩 화면 하단에 표시합니다. 향후 콘텐츠 목표인 20~30초와 구분되는 첫 렌더링 테스트입니다.

1. “아침마다 밥 챙겨 먹기 귀찮지 않나요?”
2. “저는 아침을 거르지 않는 것부터 시작했어요.”

렌더링은 고유한 임시 폴더에서 수행합니다. ffprobe로 길이(15초 ±0.1초), 해상도, 코덱, 픽셀 형식을 확인한 뒤 최종 파일을 덮어쓰기 없이 게시합니다. 실패한 임시 파일은 정리합니다. 실행에는 최종 게시에 사용하는 하드 링크를 지원하는 로컬 파일시스템이 필요하며, 현재 프로젝트 경로에서 성공했습니다.

## 기존 15초 샘플의 검증 기록

```powershell
& '.venv/Scripts/python.exe' -m unittest discover -s tests -v
```

2026-12-01 기준 테스트 **8개 통과**. 잘못된 규격·길이와 영상 스트림 누락, 실행 파일 누락, 출력 범위 제한, 기존 결과 보존을 검증했습니다.

실제 생성한 `output/test_reel.mp4`는 **70,041바이트**, ffprobe 결과는 **15.000000초·1080×1920·h264·yuv420p·30/1fps**입니다. 오디오 스트림은 없습니다. 전체 디코딩 검사는 오류 없이 완료됐으며, 3초와 10초의 확인용 이미지에서 두 한국어 자막과 Mock 표시가 잘림 없이 보이는 것을 확인했습니다. 확인용 이미지는 `output/test_reel_frame_1.png`, `output/test_reel_frame_2.png`입니다.

```powershell
$ffprobePath = Join-Path (Split-Path $ffmpegPath) 'ffprobe.exe'
& $ffprobePath -v error -show_entries 'stream=codec_type,codec_name,width,height,pix_fmt,avg_frame_rate:format=duration,size' -of json 'output/test_reel.mp4'
& $ffmpegPath -hide_banner -v error -xerror -nostdin -i 'output/test_reel.mp4' -f null NUL
```

## 폴더 구조

```text
Sunny-AI-Reels/
├── AGENTS.md
├── README.md
├── .env.example
├── .gitignore
├── pyproject.toml
├── assets/
│   ├── face/
│   │   ├── original/
│   │   └── character/
│   ├── voice/
│   ├── products/
│   └── music/
├── config/
├── app/
│   ├── planner/
│   ├── script_writer/
│   ├── prompt_builder/
│   ├── video_generator/
│   ├── voice_generator/
│   ├── editor/
│   ├── subtitle/
│   └── quality_check/
├── output/
├── jobs/
├── logs/
└── tests/
```

## 자료 준비

| 자료 | 저장 위치 |
|---|---|
| 실제 얼굴 원본 사진 | `assets/face/original/` |
| AI 캐릭터 이미지 | `assets/face/character/` |
| 실제 목소리 샘플 | `assets/voice/` |
| 실제 제품 이미지·정보 | `assets/products/` |
| 사용 권한이 있는 배경음악 | `assets/music/` |

사진과 음성 샘플을 임의로 생성하거나 가져오지 않습니다. 파일 추가 시 자동 인식하는 기능은 추후 구현 대상입니다. 현재 자동 감지 기능은 없습니다. 자료의 존재는 외부 전송에 대한 동의를 의미하지 않습니다.

## 향후 구현 계획

다음 항목은 현재 구현 범위에 포함되지 않습니다.

1. 콘텐츠 주제 선정과 기존 콘텐츠 중복 검사
2. AI 기반 대본·프롬프트 생성 및 주제별 다양화 (템플릿 Mock 대본·장면별 프롬프트는 구현 완료)
3. 독립적인 Provider를 통한 영상·음성 생성
4. 배경음악·고급 전환·자동 자료 선택 (명시한 로컬 이미지/영상과 장면별 자막 합성은 구현 완료)
5. 콘텐츠 기준과 다양한 입력의 품질 검사 (로컬 영상 규격·전체 디코딩 검증은 구현 완료)
6. AI 기반 인스타그램 캡션·해시태그 생성 (템플릿 Mock 생성은 구현 완료)

Provider 후보는 Google Flow / Veo, HeyGen, ElevenLabs입니다. 실제 API 지원 범위와 이용 조건은 연동 전에 확인합니다. FFmpeg는 로컬 편집 도구로 사용할 예정입니다.

외부 AI 호출 없는 고정 샘플 Mock 렌더링을 구현했습니다. Mock 결과를 실제 얼굴·목소리를 사용한 결과로 표시하지 않습니다.

현재 Flow 크레딧이 소진된 상태이므로 유료 API 호출이나 외부 영상 생성을 진행하지 않습니다. 자동 제작 목표에는 인스타그램 자동 게시 권한이 포함되지 않습니다.

## 보안과 진행 방식

- API 키는 추후 `.env`로 관리하고 코드·문서·로그에 기록하지 않습니다.
- Git 추적 전에 `.gitignore`를 준비하여 `.env`와 얼굴·음성 등 비공개 자료의 추적을 방지합니다.
- 얼굴·음성 파일을 사용자 동의 없이 외부에 전송하지 않습니다.
- 유료 API 호출 전에 반드시 사용자 승인을 받습니다.
- 기존 파일을 먼저 확인하며 임의로 덮어쓰지 않습니다.
- 단계마다 결과와 오류 원인·해결 방법을 설명하고, 다음 단계 전에 사용자 확인을 기다립니다.
- 실제 구현하거나 검증하지 않은 기능을 완료했다고 보고하지 않습니다.

## 기본 Python 설정

`pyproject.toml`은 uv가 관리할 비배포형 프로젝트 설정입니다. Python 3.12 이상을 요구하며 외부 의존성은 없습니다. 실행 진입점은 대본 기획 `python -m app.planner.reel_plan`, JSON 영상 제작 `python -m app.editor.script_reel`, 기존 영상 샘플 `python -m app.editor.local_reel`입니다.

`.env.example`에는 향후 설정 후보와 빈 인증 값만 있습니다. `.env` 자동 로딩은 구현하지 않았습니다. Gemini 어댑터는 프로세스 환경변수 `GEMINI_API_KEY`의 존재만 확인하며 키가 있어도 실제 호출은 차단합니다. `.env.example`의 플래그는 외부 전송을 활성화하지 않습니다. 실제 transport 연결은 별도 승인과 구현이 필요합니다.

`.gitignore`는 `.env` 계열 파일, 개인 자료가 들어갈 `assets/`, 작업 내역과 생성 결과가 들어갈 `jobs/`, `output/`, `logs/` 등을 제외합니다. `.env.example`은 추적할 수 있습니다. Git은 빈 폴더를 저장하지 않으므로 현재 폴더 구조는 이 PC에만 존재하며 저장소 복제만으로 재생성되지 않습니다. 이미 추적된 파일에는 ignore 규칙이 소급 적용되지 않습니다.

이전 단계에서 Python 3.11의 표준 라이브러리 `tomllib`로 TOML 문법과 주요 설정을 검증한 기록이 있습니다. 이번 구현은 기존 Python 3.12.13에서 테스트와 실제 렌더링을 검증했습니다. 프로그램·의존성을 설치하거나 `uv sync`, `uv run`을 실행하지 않았습니다.

## 실행·쓰기 재점검 (2026-12-01)

- 일반 격리 명령 실행은 프로세스 시작 전 `helper_unknown_error: setup refresh had errors`로 실패했습니다. 정확한 내부 원인은 확인하지 못했습니다.
- 사용자 승인으로 권한을 확장한 PowerShell 명령에서 프로젝트 경로 확인, 고유한 임시 파일 생성·기록·읽기 검증·삭제가 모두 성공했습니다. 검사 파일이 제거된 것도 확인했습니다. 이 결과는 일반 격리 실행 도구가 복구되었다는 의미는 아닙니다.
- `python --version`: Python 3.11.4.
- `& '.venv/Scripts/python.exe' -I -c 'import sys; print(sys.version); print(sys.executable)'`: Python 3.12.13, 현재 프로젝트의 가상환경 경로 확인.
- `py -0p`: Python 3.11 및 Astral/CPython 3.12.13 표시.
- 아래 경로의 `ffmpeg.exe -version` 및 같은 폴더의 `ffprobe.exe -version`: 모두 9.1 실행 성공. 이후 로컬 샘플 렌더링·인코딩과 규격 검증까지 완료했습니다.

```text
C:\Users\user\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg.Shared_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build-shared\bin\ffmpeg.exe
```

초기 점검 시 `app/`, `tests/`, `config/`에는 구현 파일이 없었습니다. 이후 이번 요청 범위의 로컬 렌더러와 테스트를 추가했습니다. 외부 API 호출, 개인 자료 전송, 프로그램 설치, Git 스테이징·커밋은 하지 않았습니다.
