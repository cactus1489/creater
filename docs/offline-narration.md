# Heami 로컬 내레이션

기존 `app.pipeline`의 local-mock 6단계와 FFmpeg 믹서를 그대로 사용한다.
별도 Pipeline/Engine, 외부 TTS, 설치, 온라인 생성 활성화는 없다.
화면은 기존 Mock 이미지이며, 음성은 Windows System.Speech의
`Microsoft Heami Desktop`이다. 개인 목소리의 복제나 입력이 아니다.

## 준비와 실행

Python 3.12+, 설치되어 있는 Heami, FFmpeg/FFprobe, 맑은 고딕이 필요하다.
Heami가 없으면 설치하거나 다른 엔진으로 전환하지 않고 실패한다.
PowerShell은 Windows PowerShell의 System.Speech를 사용하며 문장은 stdin의
JSON 데이터로 전달한다. SSML이나 bookmark 타이밍은 사용하지 않는다.

프로젝트 루트의 PowerShell에서 **새 run_id**를 지정한다.

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
$ffmpeg = (Get-Command ffmpeg.exe -ErrorAction Stop).Source
$runId = 'heami_' + [guid]::NewGuid().ToString('N').Substring(0, 10)
$script = "jobs/narration_inputs/$runId/script.json"
$bundle = "output/pipeline/$runId/narration"

& '.\.venv\Scripts\python.exe' -B -m app.planner.reel_plan --topic '아침 챙겨 먹기' --duration 24 --output $script
if ($LASTEXITCODE -ne 0) { throw 'PLAN_FAILED' }
& '.\.venv\Scripts\python.exe' -B -m app.editor.narration --script $script --output-dir $bundle
if ($LASTEXITCODE -ne 0) { throw 'NARRATION_FAILED' }
& '.\.venv\Scripts\python.exe' -B -m app.pipeline run --run-id $runId --topic '아침 챙겨 먹기' --duration 24 --mode local-mock --ffmpeg $ffmpeg --audio-config "$bundle/narration.audio.json" --json
```

`app.pipeline`은 여전히 topic으로 기존 대본을 생성한다. 따라서 입력 대본의
주제·길이·장면 ID·내레이션·배치 시각이 그 대본과 일치해야 한다.
임의 대본을 topic 기반 Pipeline에 몰래 대체하지 않는다. 다른 유효한 대본은
기존 `app.editor.script_reel` 직접 렌더 경로를 이용할 수 있다.
Pipeline의 공유 Fake ledger에 기존 정책 제한이 있으면 기존처럼 대기/차단한다.
이번 기능은 그 제한을 우회하지 않는다.

동일 `$runId`와 같은 인자로 Pipeline run을 반복하거나 아래처럼 재개한다.
완료된 단계와 영수증, WAV, manifest, MP4는 재생성하지 않는다.

```powershell
& '.\.venv\Scripts\python.exe' -B -m app.pipeline resume --run-id $runId --json
```

## 출력과 검증

`output/pipeline/<run_id>/narration/`:

- `source_script.json`: 입력 대본의 바이트 복사본
- `audio/narration/scene-001.wav` … `scene-005.wav`: 원본 장면별 음성
- `audio/narration/voice.wav`: 장면 시작 시각에 원본 PCM을 배치한 전체 음성
- `narration.audio.json`: 기존 형식의 `{"voice":"audio/narration/voice.wav"}`
- `narration.manifest.json`: 마지막에 게시하는 완료 표식

최종 영상은 기존 `output/pipeline/<run_id>/render-001/reel.mp4`에 저장된다.
Manifest 전용 필드를 audio_config에 추가하지 않는다. 알 수 없는 audio_config
필드는 기존대로 거부된다. BGM은 별도 기존 오디오 설정에 명시적으로 지정할 수
있으며, voice에 위 전체 WAV를 지정하면 manifest 검증은 유지된다.
새 run을 위해 미리 만들어진 출력 폴더는 정상 내레이션 bundle만 포함할 때만
허용한다. 기존 영상·다른 파일·미완성 bundle이 있는 출력 폴더는 허용하지 않는다.

모든 WAV는 16kHz/PCM16/mono이다. 프레임 수와 실제 읽힌 PCM 바이트 수,
SHA-256, 장면 ID와 시간, 원본 대본, 합성 음성과 패딩까지 재검증한다.
`duration_ms = frame_count * 1000 / 16000`이므로 0.0625ms 단위를 보존한다.
start_ms는 장면 시작, end_ms는 WAV 끝, scene_end_ms는 장면 슬롯 끝이다.
이는 실제 발화 구절/단어 정렬을 뜻하지 않는다.

한 프레임이라도 장면 슬롯을 넘으면 `NARRATION_DURATION_EXCEEDS_SCENE`에
scene_id/duration_ms/allowed_ms/excess_ms를 기록한다. 자동 절단·속도 변경은 없다.
실패한 부분 결과는 남기며 같은 폴더를 자동 복구/덮어쓰지 않는다. 원인을 확인하고
대본을 검토한 뒤 새 출력 폴더로 준비한다. 음성이 짧으면 합성 voice.wav의 해당
장면 끝까지 0 PCM을 채운다. 원본 WAV는 수정하지 않는다.

Pipeline config에는 별도 narration binding(상대 manifest 경로·SHA-256)이
포함되어 기존 config_hash/단계 영수증/audio_verified의 입력 해시에 반영된다.
resume 전에 모든 WAV 및 manifest와 생성 계획을 다시 검증하고, 렌더러도
실행 전과 MP4 게시 직전에 재검증한다. 기존 일반 오디오의 패딩/믹싱/절단 계약은
변경하지 않으며, 이 내레이션 입력은 이미 정확한 영상 길이로 검증되어 있다.

## 테스트

일반 테스트는 모의 TTS이며 실제 Heami는 명시적으로 활성화한다.

```powershell
$env:SUNNY_TEST_FFMPEG = (Get-Command ffmpeg.exe -ErrorAction Stop).Source
$env:SUNNY_TEST_HEAMI = '1' # Windows 실제 로컬 엔진 검증만 opt-in
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_narration.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_reel_pipeline_ffmpeg.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_pipeline_audio_ffmpeg.py' -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```

Windows 다중 프로세스 테스트가 포함되므로 전체 테스트는 위 표준 모듈 명령으로
실행한다. stdin으로 전달한 별도 Python 테스트 래퍼는 spawn 재시작에 부적합하다.

경로는 명시적인 프로젝트 jobs 입력과 output 출력으로 제한하고, UNC/네트워크
드라이브·경로 이탈·심볼릭 링크·재분석 지점·하드링크 파일을 거부한다.
동일 Windows 계정의 악의적인 동시 파일 교체를 OS 수준으로 차단하는 기능은
아니다. 기존 미해결 OS 쓰기 권한 위험과 Online 생성 차단은 그대로 유지된다.
일반 테스트의 모의 PCM과 실제 Heami 결과는 manifest의 simulated로 구분한다.
음성 청취 품질과 구절/단어 정렬, 사용자 자료, BGM 사용 권한은 자동 테스트의
검증 범위가 아니다. 기존 장면 단위 ASS 자막을 유지한다.

## 실제 생성 확인 자료

아래 검증은 기존 작업/공유 Fake ledger를 변경하지 않도록 기존 Pipeline CLI의
RUNS_ROOT만 `jobs/heami_reel_check_6a999b68dc/runs`로 격리했다. Pipeline/Engine
코드는 동일하며 출력 루트는 기존 output/pipeline이다. 앞의 사용 예시는 새 일반
run의 명령이다. 이 격리 검증 run의 정확한 재실행·resume 인자는 evidence.json의
commands에 저장돼 있다.

- MP4: `output/pipeline/heami_6a999b68dc/render-001/reel.mp4`
- Manifest: `output/pipeline/heami_6a999b68dc/narration/narration.manifest.json`
- 실행/FFprobe/디코딩/불변성 증거: `jobs/heami_reel_check_6a999b68dc/evidence.json`
- 24초, 5장면, 1080×1920, 30fps, H.264/AAC, 영상·음성 길이 차이 0초
- 장면 WAV: 2965 / 3715 / 3935 / 4725 / 3060ms, 전체 voice.wav 24000ms
- 원본 PCM과 장면별 배치·무음 패딩 검증, 전체 영상·음성 디코딩 종료 코드 0
- 재준비·동일 run·resume 후 53개 파일 SHA-256 및 수정 시각 불변
- 별도 `물 마시기` 대본 첫 장면 3105ms가 3000ms를 105ms 초과하여
  `NARRATION_DURATION_EXCEEDS_SCENE`, 종료 코드 1로 거부됨
- 청취 품질 평가는 수행하지 않음
