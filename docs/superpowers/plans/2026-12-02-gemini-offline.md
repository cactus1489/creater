# Gemini adapter offline implementation

Scope: 사용자 요청에 따라 구현과 로컬 테스트만 수행한다. 실제 API·사진 전송·설치·동의 변경은 없다.

Approach: 기존 BaseImageProvider에 GeminiImageProvider를 추가하되 네트워크 transport는 구현하지 않는다. generate는 환경변수 키·전송 동의·참조 ID·작업 예산을 검사한 뒤 항상 EXTERNAL_PROVIDER_EXECUTION_DISABLED로 중단한다. 전송 동의를 우회하는 테스트 모드는 만들지 않는다. 요청 payload 구성 및 가짜 API 응답 저장은 독립적인 로컬 함수로 검증한다. 기존 Mock pipeline은 그대로 유지하고 Gemini 선택 시 기존 외부 Provider 차단이 적용된다.

Data: ImageRequest에 reference_image_ids(tuple), model, output_resolution 선택 필드를 추가한다. 원본 경로와 API key는 요청 repr·보고서에 넣지 않는다. 프롬프트는 repr에서 제외한다. 참조 파일은 현재 단계에서 읽어 payload로 만들지 않는다. 순수 payload builder는 명시적으로 제공된 bytes만 다루며 파일·네트워크 접근이 없다.

Pricing: 2026-12-02 공식 Gemini Developer API Standard 가격표 기준 flash-image와 pro-image의 모델별 입력/텍스트 출력 단가 및 해상도별 이미지 단가를 기록한다. Decimal 사용, scene별 입력 예상 토큰과 텍스트/사고 출력 예약 토큰을 명시하며 모두 합산한 작업액을 예산과 비교한다. 이는 실제 청구 상한 보장이 아니며 외부 countTokens도 사용하지 않는다. 미확인 모델/해상도·음수·NaN·중복 장면은 거절한다. 신규 JSON 보고서는 jobs 아래 덮어쓰기 없이 기록한다.

Response: generateContent inlineData PNG만 지원하는 제한된 계약이다. 크기·PNG 구조/CRC/압축 픽셀 데이터를 검증한 뒤 jobs 내부 새 PNG로 게시한다. RGB/RGBA 8-bit non-interlaced만 허용하며 다른 형식은 안전한 오류로 거절한다. API 오류·timeout·안전 차단·여러 이미지·빈 이미지·잘못된 base64를 정규화한다. 원본/기존 결과는 덮어쓰지 않는다.

- [x] 실패 테스트 작성 및 RED 확인
- [x] Provider·요청 필드·비용·로컬 응답 검증 구현
- [x] 전체 테스트와 네트워크 차단·기존 파일 SHA256 확인
- [x] 문서·검토·완료 보고

## Verification

- 2026-12-02 Python 3.12.13, 기존 FFmpeg 9.1 사용. 설치·동의 변경·실제 API 호출 없음.
- 신규 Gemini 테스트 14개 통과. 기존 73개 포함 총 87개, 63.151초, OK, skip 없음. 전체 suite 실행에서 socket.socket/create_connection/getaddrinfo를 차단했고 OUTER_NETWORK_ATTEMPTS=0. 신규 Gemini 각 테스트도 독립적으로 같은 경계를 차단하고 시도 0을 확인했다.
- SHA256 기준 기존 assets/jobs/output 90개 모두 보존. 새 파일은 jobs/gemini_offline_check/cost_estimate.json 하나. 실제 사용자 사진 및 동의 데이터 변경 없음.
- 실제 CLI: README의 오프라인 견적 명령 성공, 5장면 예상 USD 0.352500, external_api_used=false. API key를 요구하거나 참조 파일을 로딩하지 않는 견적이며 동의/참조 검증 플래그는 false.
- 신선한 읽기 전용 코드 검토에서 중요한 차단 결함 없음. 실제 Provider generate는 현재 동의가 승인되어도 실행을 중단하고, pipeline도 Gemini를 호출 전에 거절한다.
- 실제 서비스의 timeout·응답 호환·사진 일관성·청구액은 아직 실측하지 않았으며, 가짜 응답/TimeoutError/HTTP 상태로 계약만 검증했다.

Sources: https://ai.google.dev/api/generate-content ; https://ai.google.dev/gemini-api/docs/image-generation ; https://ai.google.dev/gemini-api/docs/pricing
