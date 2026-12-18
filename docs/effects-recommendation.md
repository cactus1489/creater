# 오프라인 장면 연출 추천 1단계

`app.editor.effects_recommender`는 기존 대본의 대사와 `video_description`만 읽는 로컬 규칙 추천기다. 이미지 생성·다운로드·음성 인식·외부 AI·렌더링을 실행하지 않는다. 이미지 설명은 원문을 그대로 검수 화면에 표시한다. 새 Pipeline이나 설정 스키마를 만들지 않는다.

## 검수 후 기존 Pipeline에 연결

프로젝트 루트의 PowerShell에서 실행한다. `script.json`은 기존 planner가 저장한 유효한 5장면 대본이어야 한다.

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$ffmpeg=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
$ffprobe=Join-Path (Split-Path $ffmpeg) 'ffprobe.exe'
& '.\.venv\Scripts\python.exe' -B -m app.editor.effects_recommender `
  --script 'jobs/my_script/script.json' `
  --output-dir 'jobs/my_script/recommended' `
  --sound-catalog 'jobs/my_script/sounds.json' --ffprobe $ffprobe
```

선택적 효과음 catalog:

```json
{"version":1,"sounds":{"pop":"assets/sfx/pop.wav","ding":"assets/sfx/ding.wav"}}
```

직접 준비하고 사용 권한을 확인한 기존 로컬 파일만 지정한다. 자동 탐색·다운로드는 없다. 허용 종류는 `pop`, `whoosh`, `ding`, `impact`, `tap`이며, 파일은 기존 효과 설정의 `assets/sfx`, `jobs`, `output` 경로 제한을 따른다. 개인 음성 폴더는 허용하지 않는다. catalog 전체의 경로를 확인하고, 실제 선택한 소리는 기존 `capture_effects()`로 형식·길이·해시·볼륨 중첩을 검증한다. catalog가 없거나 추천 종류의 파일이 없으면 추천 근거만 남기고 소리를 적용하지 않는다.

출력은 `effects.auto.json`, `review.json`, `review.md`다. 기본 CLI는 검수 표와 경로를 표시하며 `--json`은 경로 응답만 출력한다. 응답의 `status=review_required`, `render_executed=false`는 실행 승인이 아니다. JSON에는 대사·설명·주제·분위기·강조어·이미지 역할·규칙 ID·매칭 문자열·이유·추천/적용 값·자동/수동 출처를 기록한다. 검수 Markdown에는 장면별 대사·설명·효과·근거를 표시한다.

검수 후 기존 CLI에 연결한다. 아래 run ID와 파일은 실제 새 작업에 맞게 지정한다.

```powershell
& '.\.venv\Scripts\python.exe' -B -m app.pipeline run `
  --run-id 'my_reviewed_reel' --topic '아침 챙겨 먹기' --duration 24 `
  --mode local-mock --ffmpeg $ffmpeg --ffprobe $ffprobe `
  --layout-config 'config/reels-layout.json' `
  --audio-config 'output/my_narration/narration.audio.json' `
  --effects-config 'jobs/my_script/recommended/effects.auto.json' --json
```

기존 Pipeline은 topic에서 대본을 생성한다. 따라서 추천 입력 대본과 Pipeline의 topic·길이·장면 내용이 같은지 확인한다. 다른 대본이라면 해당 대본을 받는 기존 `render_script()`를 사용한다. 추천기는 기존 Pipeline의 대본을 바꿔 끼우지 않는다. 내레이션도 기존 manifest 검증 및 `audio_config.voice` 계약을 따른다.

## 규칙과 제한

우선순위는 방향 등장 → 퇴장 → 전체 구도 → 대상 등장 → 사실 강조 → 장면 전환 → 기본 static이다.

| 근거 | 애니메이션 | 효과음 후보 |
|---|---|---|
| 아래에서 등장 | slide_up | pop |
| 위에서 내려옴 | slide_down | pop |
| 시각 대상 퇴장 | fade_out | whoosh |
| 전체 모습·줌 아웃 | zoom_out | 없음 |
| 새 대상 등장·식탁에 놓기·클로즈업 | zoom_in | 등장·배치일 때만 pop |
| 핵심 사실·기억하세요·명시적 반전 | emphasis | ding, 반전이면 impact |
| 다음 장면·화면 전환 | fade_in | whoosh |
| 손·버튼 등의 명시적 접촉 | 기존 시각 규칙 또는 static | tap |
| 근거 없음·단순 설명·부정된 동작 | static | 없음 |

반전 효과음의 우선순위가 가장 높다. 다음은 등장, 전환, 강조, 접촉 순이다. 자동 효과음은 장면당 최대 1개, 영상 전체 최대 2개, 볼륨 0.12다. 기존 믹서의 최대 볼륨·피크 제한·내레이션 기반 SFX ducking을 재사용한다. 수동 소리 개수만큼 자동 소리 예산을 줄인다. 수동 소리가 2개보다 많으면 자동 소리는 추가하지 않으며, 기존 수동 설정 검증 계약은 그대로 유지한다.

자동 시작은 장면 시작 0ms다. emphasis 300ms, fade/slide 900ms, zoom 1200ms이며 장면 길이 이내로 제한한다. 이는 화면 연출 시점이며 실제 단어의 발화 시각을 추론한 값이 아니다. 주제·분위기도 제한된 어휘 규칙에 불과하며 복합 문맥, 비유, 모든 부정문을 이해한다고 보장하지 않는다. 중요한 연출은 사람이 검수한다. 이미지가 없는 장면은 기존 렌더러의 동작을 따른다.

## 수동 우선 및 재실행

기존 effects JSON을 `--manual-effects 파일.json`으로 전달한다. 장면의 `animation`과 `sound_effects` 각각 존재하는 필드가 자동값보다 우선한다. animation 객체는 전체 교체되고 생략 속성에는 기존 기본값이 적용된다. 빈 `sound_effects: []`는 자동 소리를 끈다. 수동 애니메이션만 지정하면 자동 소리는 유지된다. 알 수 없는 필드·종류·잘못된 시간·경로를 허용하지 않는다.

```json
{"version":1,"scenes":[{"scene_id":5,"animation":{"type":"static"},"sound_effects":[]}]}
```

동일 입력·소리로 같은 출력 디렉터리에 재실행하면 기존 파일의 바이트와 수정 시간을 보존한다. 입력·선택한 소리·결과가 달라졌거나 불완전한 번들이 있으면 실패하며 덮어쓰지 않는다. 파일 게시 도중 중단되면 불완전 디렉터리가 남을 수 있다. 검토 후 새 디렉터리를 지정한다. 동시 내보내기의 한쪽은 실패할 수 있으며 여러 파일의 단일 트랜잭션을 주장하지 않는다.

`effects.auto.json`은 렌더링 전 직접 수정할 수 있다. 이때 `review.json`의 원래 해시·근거는 자동으로 갱신되지 않는다. 최신 검수 근거를 남기려면 수정한 JSON을 `--manual-effects`로 전달하고 새 출력 디렉터리에 다시 내보낸다. 기존 Pipeline은 전달된 최종 JSON을 캡처하고 resume 시 무결성을 검사하므로, 렌더링 후 같은 설정을 수정하면 재개가 거부된다.

## 검증

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_effects_recommender.py' -v
$env:SUNNY_TEST_FFMPEG=$ffmpeg
$env:SUNNY_TEST_HEAMI='1'
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_effects_recommender_ffmpeg.py' -v
```

일반 테스트는 가짜 PCM WAV만 사용한다. opt-in 통합 테스트는 Windows Heami와 합성 사각형·효과음을 기존 ASS/레이아웃/FFmpeg와 함께 렌더링하고 전체 디코딩 및 원본 불변성을 확인한다. 발화 단어 정렬, 픽셀 의미 분석, 자연스러운 소리의 주관적 청취 평가는 구현 범위 밖이다. 보안·온라인 승인·비용·WSB는 변경하지 않으며 실제 외부 제출은 활성화하지 않는다.
