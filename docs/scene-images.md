# 로컬 장면 이미지와 Visual Bible

기존 `app.pipeline`의 선택적 이미지 입력이다. `--image-config`가 없으면 기존 Mock 이미지 생성·프롬프트·영수증은 그대로 동작한다. 외부 API, 이미지 다운로드, 브라우저, Flow/Runway, 결제, 업로드를 실행하지 않는다. `submission_allowed=false`를 유지한다.

## 스타일과 실제 이미지의 구분

스타일 ID는 영상 전체에 `photorealistic_editorial`로 고정한다. 공통 지침은 자연스러운 카메라 사진 질감과 피부·사물 표면, 왼쪽 자연 확산광과 현실적인 그림자, 중립 5000K 및 따뜻한 베이지·네이비 색보정, 중간 명암·낮은 채도, 세로 구도다. HDR·인공 광택·만화 표현 및 이미지 안 제목·자막·로고·워터마크를 금지한다. 제목과 대사는 기존 ASS 렌더러에서만 처리한다.

이 값은 **스타일 의도**다. 픽셀이 실제 사진인지, 같은 인물인지, 텍스트가 없는지 자동 판별하지 않는다. 모든 행의 `photorealism_verified`는 false다. 실제 실사 이미지가 준비되지 않은 실행은 실사 완성으로 표시하지 않는다.

- `local_image`: 명시적으로 제공한 로컬 이미지. 파일 검증은 사진 여부나 권리 검증을 뜻하지 않는다.
- `generated_local`: 사용자가 이미 생성해 제공한 AI 이미지 파일. 실제 사진·Mock과 구분하며 이 프로그램이 생성했다는 뜻이 아니다.
- `offline_fixture`: 사용자가 Fixture로 표시한 파일 또는 기존 Mock Provider가 만든 비개인 도형 PNG.
- `mock_fallback`: 미지정·누락·손상·제외에 따른 기존 Mock 대체 이미지. 사유를 기록한다.

파일을 자동 탐색하지 않는다. 기존 개인 사진·음성 폴더는 조회하지 않으며 실제 인물 복제나 참조 이미지 전송 기능도 없다. 사진의 사용 권한과 화면상 스타일·인물·공간 일관성은 사용자가 확인해야 한다.

local_image가 선택된 실행은 결과의 personal_material_used를 null(미확인)로 기록한다. 로컬 경로라는 이유만으로 비개인 자료라고 확정하지 않는다. 기존 Mock·Fixture 기본 경로의 동작은 유지한다.

## 설정

`jobs/my_scene_images/images.json` 예시:

```json
{
  "version": 1,
  "visual_style_id": "photorealistic_editorial",
  "asset_directory": "jobs/my_scene_images/content",
  "continuity": {
    "characters": [],
    "spaces": [{"id":"kitchen","description":"왼쪽 창문, 중앙 나무 식탁, 오른쪽 싱크대 구조 유지","scene_ids":[1,3,4,5]}],
    "objects": [{"id":"cup","description":"동일한 흰색 무광 컵과 나무 쟁반","scene_ids":[1,5]}]
  },
  "scenes": [
    {"scene_id":1,"source":"local","file":"assets/scene_images/table.png","review_status":"pending"},
    {"scene_id":2,"source":"fixture"}
  ],
  "manual_overrides": []
}
```

알 수 없는 필드, 다른 스타일, 중복 장면 ID, 1~5 밖의 장면 참조를 거부한다. `source`는 `local`, `generated_local`, `fixture`, `exclude`만 허용한다. local과 generated_local은 file이 필수이고 fixture는 file이 없으면 기존 Mock 도형을 생성한다. generated_local에는 1~2000자의 matching_reason도 필수이며 이 필드는 다른 source에 허용하지 않는다. `review_status`는 pending/approved/rejected이며 기본 pending이다. 승인 값은 로컬 검수 주석이며 인증된 승인·실사 인증·온라인 실행 권한을 뜻하지 않는다. 누락·손상으로 fallback이 선택되면 기존 원본의 approved 표시를 대체 이미지에 이전하지 않고 pending으로 돌린다.

반복 인물은 `characters`에 `id`, `description`, `scene_ids`를 명시한다. description에 외형·머리·연령대·의상·소품을 적는다. 반복 인물이 없으면 빈 목록으로 두며 가상의 인물을 임의로 추가하지 않는다. 공간과 사물도 같은 구조다. 전체 영상의 색감·조명·사진 질감·카메라·배경 분위기, 유지할 요소와 변경 가능한 요소를 Visual Bible에 기록한다. 각 프롬프트는 동일 bible_id와 공통 스타일, 해당 장면에 지정된 고정 요소를 참조한다. 대사와 이미지 설명 원문은 변경하지 않는다.

## 파일 검증과 Provider

`LocalImageProvider.inspect()`와 `OfflineFixtureProvider.inspect()`는 동일 파일 검증 계약을 사용한다. Fixture Provider의 `write()`는 기존 `MockImageProvider`를 재사용한다. `SceneImageProvider`는 로컬 이미지의 검증 증거를 반환하는 Protocol이며 네트워크 실행 API를 공개하지 않는다. 기존 `BaseImageProvider`와 기존 Mock 전용 generation Pipeline의 외부 실행 차단은 그대로 유지한다.

- PNG: RGB 8-bit, non-interlaced. 기존 PNG CRC·픽셀 검증 재사용. RGBA·팔레트 PNG는 이번 버전에서 지원하지 않는다.
- JPG/JPEG, BMP: FFprobe로 규격을 확인하고 FFmpeg로 단일 이미지 디코딩. 형식을 명시하고 `file,pipe` 프로토콜만 허용하여 이미지 시퀀스 및 외부 참조를 열지 않는다.
- GIF, WebP, SVG 등은 미지원이다. 파일은 최대 32MiB, 각 변 128~4096px, 최대 16MP, 가로/세로 비율 0.25~4다. 9:16이 아닌 이미지도 기존 contain/pad로 전체를 보존한다.
- 이미지 경로는 프로젝트 `assets/scene_images`, `assets/images`, `assets/generated/morning_reel`, `jobs`, `output` 내부만 허용한다. 다른 assets/generated 하위 경로를 일괄 허용하지 않는다. `jobs/browser_profiles`, URL/UNC, 경로 이탈, 링크 경로를 거부한다. 설정은 config/jobs/output, content 저장 디렉터리는 명시된 jobs/output 내부다.

사용자가 제공한 AI 생성 이미지의 설정 예시는 다음과 같다. 외부 생성 API는 호출하지 않는다.

```json
{"scene_id":1,"source":"generated_local","file":"assets/generated/morning_reel/scene_01_morning_table.png","review_status":"approved","matching_reason":"가방 옆 식사 전 식탁과 컵이 보임"}
```

generated_local 검수 행에는 기존 필드 외 source_path, sha256, width, height, matching_reason, generation_origin을 기록한다. review_methods는 파일·해시 검증과 호출자 주석을 구분하며 사람의 시각 검수를 프로그램이 증명하지 않는다고 명시한다. AI 생성 출처는 사용자 선언이며 생성 이력의 독립 인증이 아니다. 별도 시각 검수 기록과 최종 사람의 시청 평가는 구분해 보관한다. 파일이 누락되거나 손상되어 Mock fallback을 사용하면 generated_local로 표시하지 않는다.

소스 없음·형식/디코딩 실패는 사유가 있는 Mock fallback이다. 잘못된 경로·설정, 권한 오류, 봉인된 원본/산출물의 변경은 조용히 fallback으로 대체하지 않고 실패 또는 resume 차단한다.

## 렌더링 전 검수

기존 planner 대본을 입력으로 별도 검수 번들을 만들 수 있다. 이는 MP4를 만들지 않는다.

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$ffmpeg=(Get-Command ffmpeg.exe -ErrorAction Stop).Source
$ffprobe=Join-Path (Split-Path $ffmpeg) 'ffprobe.exe'
& '.\.venv\Scripts\python.exe' -B -m app.image_generator.scene_images `
  --script 'jobs/my_scene_images/script.json' --image-config 'jobs/my_scene_images/images.json' `
  --output-dir 'jobs/my_scene_images/review-v1' --run-id 'my_images_v1' `
  --ffmpeg $ffmpeg --ffprobe $ffprobe
```

출력 파일:

- `visual-bible.json`: 영상 공통 시각 기준
- `scene-image-prompts.json`: 공통·장면별 지침을 분리한 프롬프트
- `image-review.json`: run_id, scene_id, visual_style_id, prompt, image_source, image_path, image_sha256, image_width/height, review_status, manual_override, fallback_used, 사유, 원본 경로
- `image-hashes.json`: 원본·이미지 콘텐츠 경로와 해시
- `source_script.json`, `script.generated.json`, `images/<sha256>.<확장자>`: 기존 렌더러 입력과 run별 스냅샷

검수의 `image_path`는 공유 content 파일이고 `render_image_path`는 동일 바이트의 run별 스냅샷이다. 실제 렌더러는 스냅샷을 사용한다. 기존 영수증 경로 제한은 확대하지 않는다. content 파일의 SHA가 동일하면 재사용하고, 변경된 이미지에만 새 content 파일을 게시한다. 각 run은 자기 영수증을 위해 별도 바이트 스냅샷을 가진다. 이 content 캐시는 기존 ArtifactStore에 자동 등록하는 기능이 아니다.

## 수동 교체·제외

`manual_overrides`의 같은 scene_id 행이 scenes의 전체 선택 행보다 우선한다.

```json
{"scene_id":3,"source":"local","file":"assets/scene_images/replacement.jpg","review_status":"pending"}
```

`{"scene_id":3,"source":"exclude"}`는 그 선택을 제외하고 명시적인 Mock fallback을 사용한다. 원본 파일을 삭제하지 않는다. 렌더링 완료 후에는 기존 설정을 고치지 말고 **새 설정 파일·새 run_id·새 검수 폴더**를 사용한다. 같은 content 디렉터리를 유지하면 바뀌지 않은 이미지 파일·해시·mtime은 유지되며, 교체 이미지에만 새 content 파일이 생긴다. 새 run의 manifest와 영상은 새 산출물이므로 이전 run의 파일을 수정하지 않는다.

## 기존 Pipeline 연결

```powershell
& '.\.venv\Scripts\python.exe' -B -m app.pipeline run `
  --run-id 'my_images_v1' --topic '아침 챙겨 먹기' --duration 24 --mode local-mock `
  --ffmpeg $ffmpeg --ffprobe $ffprobe `
  --image-config 'jobs/my_scene_images/images.json' `
  --layout-config 'config/reels-layout.json' `
  --effects-config 'jobs/my_effects/effects.auto.json' `
  --audio-config 'output/my_narration/narration.audio.json' --json
& '.\.venv\Scripts\python.exe' -B -m app.pipeline resume --run-id 'my_images_v1' --json
```

Pipeline은 기존 topic 기반 대본을 만든다. 사전 검수 대본도 동일 topic·길이의 기존 planner 결과를 사용해야 한다. 계획/requests/images/Flow Fake/render/verify 순서는 변하지 않는다. Flow 단계는 실제 이미지 생성과 무관한 기존 Fake 메타데이터 경로다. 기본 mode 이름 local-mock도 외부 실행을 허용하지 않는 기존 의미를 유지한다. opt-in 결과의 media_source만 `local_scene_image_selection`으로 구분한다.

원본·설정 해시는 최초 config에 바인딩하고 rerun/resume 및 렌더링 전후에 재검증한다. 렌더링 중 원본 변경 시 결과를 완료 처리하지 않고 거부 기록을 보관한다. 원본을 복원해도 해당 렌더링 결과를 자동 재사용하지 않는다. 이미 봉인된 파일의 변경을 새 fallback으로 숨기지 않는다. 부분 이미지 게시 후 중단 시 완성된 해시 파일은 재사용 가능하며 manifest 충돌은 덮어쓰지 않는다. 여러 파일의 단일 트랜잭션이나 전원 장애 영속성은 보장하지 않는다.

기존 Heami WAV·narration manifest·audio_config.voice·ASS·레이아웃·8종 애니메이션·5종 효과음과 믹서를 변경하지 않는다. 이미지 비율 유지와 안전 영역은 기존 renderer의 contain/pad 및 image viewport를 사용한다. image-config를 지정하고 layout-config를 생략하면 기존 config/reels-layout.json을 기본으로 바인딩하여 새 이미지가 안전 레이아웃을 사용하도록 한다. image-config가 없는 기본 Mock 경로의 레이아웃 동작은 바뀌지 않는다.

## 테스트·한계와 향후 작업

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_*scene_images.py' -v
$env:SUNNY_TEST_FFMPEG=$ffmpeg
$env:SUNNY_TEST_HEAMI='1'
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_scene_images_ffmpeg.py' -v
```

사진 미보유 환경의 통합 검증은 Fixture 기반이다. 외모·색감·공간 일관성, 이미지의 무문자 여부는 자동 시각 검사하지 않으며 사용자 검수가 필요하다. 실제 이미지 생성, 승인된 개인 참조·인물 동일성 관리, 네트워크 transport, 권리 확인, 이미지 ArtifactStore 자동 등록은 미구현이다. 향후 공급자는 별도 승인 후 기존 외부 실행 통제·비용·권한 검증을 연결하고, 생성 결과를 동일한 로컬 파일 검증 경계로 가져와야 한다. 이번 작업으로 온라인 생성 차단을 해제하지 않는다.
