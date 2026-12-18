# Online 저장소 OS 쓰기 권한 분리 설계

작성일: 2026-12-15. 상태: 설계 제안, 미구현·미배포·OS 실측 전.

이번 작업은 이 문서만 생성한다. 서비스 설치, 계정 생성, ACL/소유자 변경,
Sandbox 실행, 테스트, 네트워크, 브라우저, 운영 데이터 마이그레이션은 수행하지 않는다.
`executed=false`, `submission_allowed=false` 및 현재 생성 차단을 유지한다.
외부 네트워크 금지 조건에 따라 온라인 공식 문서 조회도 하지 않았다. 아래 Windows
API·권한 마스크·가상 계정 동작은 대상 Windows 빌드에서 별도 검증해야 할 설계다.

## 1. 확인한 현재 경계

| 실제 코드 | 현재 보장 / 제한 |
| --- | --- |
| `app/flow/online_execution_barrier.py` | 도메인 바인딩, 스레드·프로세스 잠금, 재진입·잠금 순서. Windows 계정 또는 ACL 소유권은 인증하지 않음 |
| `app/flow/online_execution_store.py` | 읽기 연결 `mode=ro`, query_only/authorizer, 쓰기 전 Barrier 소유권, DELETE journal, synchronous=EXTRA, BEGIN IMMEDIATE, CAS/UNIQUE. 다른 sqlite3 연결의 권한은 통제하지 못함 |
| Approval/Run/Ledger/Coordinator | 전용 Writer 가드와 게시 전 append-only 검사. 독립 os.replace 또는 전체 파일 롤백을 막는 OS 경계는 없음 |
| `app/flow/state_store.py` | 현재 버전의 범용 JSON API가 Online 예약 이름·저장소를 쓰지 못하도록 제한. 구버전 프로세스 및 직접 파일 API에는 적용되지 않음 |
| `app/flow/online_execution_controller.py` | 실제 Store 타입을 요구하고 공통 Barrier 안에서 조정. 현재 `test`/`local_diagnostic` 도메인만 허용하며 외부 실행은 항상 false |
| Sandbox raw 진단 | 동일 계정으로 별도 SQLite 연결과 파일 교체를 실행. 협력적 잠금의 한계를 관찰한 것이며, 그대로 보존해야 함 |

직전 호스트 회귀는 1,016 passed, 20 skipped였다. 이번 문서 작업에서는 재실행하지
않았고, 이 수치를 OS 접근 거부 또는 실제 Sandbox 신규 검증의 증거로 사용하지 않는다.
사용자 보고의 두 raw 노출은 해결된 것으로 간주하지 않는다.

## 2. 위협 모델과 권장 구조

공격자는 현재 사용자 계정 U로 실행되는 임의의 비협력 프로그램·구버전 바이너리다.
U는 Python/SQLite/파일 API를 직접 사용할 수 있다. U와 다른 보안 주체 W가 상태를
소유해야 한다. 단순히 프로세스·포트·실행 파일 이름을 분리하는 것은 부족하다.

권장안은 전용 가상 서비스 계정 후보 `NT SERVICE\SunnyAIReelsWriter`로 실행하는
Windows 서비스다. 실제 계정/SID 형식과 서비스 설정은 설치 단계에서 확인한다.
LocalSystem을 기본 선택하지 않는다. 서비스 SID와 계정 토큰을 확인하고 최소 권한으로
운영하며, 불필요한 관리자 그룹·디버그·백업·복원·소유권 취득 권한을 부여하지 않는다.

```mermaid
flowchart LR
  U[일반 사용자 U / 구버전 프로세스] -->|로컬 인증 IPC / 제한된 명령| W[전용 계정 W의 Writer 서비스]
  U -->|수정 불가| B[보호된 배포 코드·Python·설정]
  W --> C[기존 Controller / Preflight]
  C --> L[기존 공통 Barrier]
  L --> S[보호된 5개 Store / 저널 / 제어 기록]
  U -.직접 쓰기 거부 대상.-> S
```

Writer만 실제 Store 객체를 생성한다. 클라이언트는 DB 연결·파일 경로·원시 SQL·Store
객체를 받지 않고 DTO만 받는다. 내부에서는 기존 정확한 Store 타입과 공개 API를
유지한다. Fake/Offline/Engine/Pipeline은 이 서비스로 강제 전환하지 않는다.
현재 Controller의 도메인·승인·생성 차단 조건을 완화하지 않으며, 첫 서비스 검증도
합성 `local_diagnostic` 상태 조정만 대상으로 한다. 보호 배포와 실서비스 활성화는 별개다.

### 배포 경로가 보안 경계의 일부다

후보 배포 위치는 관리자 관리 `C:\Program Files\SunnyAIReelsWriter\`, 데이터 위치는
`C:\ProgramData\SunnyAIReels\Online\`다. 확정 경로가 아니며 생성하지 않았다.
부모 디렉터리의 실제 ACL이 안전한지도 확인한 뒤 선택한다.

서비스가 사용자 수정 가능한 프로젝트 소스, `.venv`, DLL, 플러그인, 환경변수 경로를
로드하면 공격자가 서비스 권한으로 코드를 실행할 수 있어 저장소 ACL이 무의미해진다.
따라서 보호된 Python·표준 라이브러리·의존성·app 릴리스·서비스 설정을 함께 배포한다.
사용자 `.env`, 현재 디렉터리, PYTHONPATH, 사용자 site-packages를 신뢰하지 않는다.
서비스 작업 디렉터리·DLL 검색 경로도 보호된 위치로 고정한다. 해시만 제공하는 사용자
수정 가능 배포 manifest는 인증 근거가 아니다. 배포 승인 주체가 관리하는 릴리스만 쓴다.

현재 AGENTS.md는 프로젝트 파일을 프로젝트 아래에 만들도록 규정한다. 이번 문서는
그 경로 안에만 생성한다. 향후 위 외부 보호 배포 경로를 사용하려면 명시적인 예외
승인이 필요하다. 개발 프로젝트 부모가 U에게 교체 가능한 상태에서 하위 폴더 ACL만
보강하는 안은 권장하지 않는다. Fake 경로를 보호하려고 개발 트리 전체 권한을 임의로
변경하는 방법도 사용하지 않는다.

## 3. 대안 비교

| 대안 | 장점 | 한계 / 판단 |
| --- | --- | --- |
| 같은 계정 U의 별도 프로세스 | 변경 적음 | 원시 파일 접근·프로세스 조작 가능성이 남음. 목표 달성 안 됨 |
| U의 restricted token/AppContainer 클라이언트만 사용 | 일부 클라이언트 권한 축소 | 제한되지 않은 다른 U 프로세스가 남으면 우회 가능. 단독 해결책 아님 |
| 별도 로컬 사용자 W의 실행 프로세스 | 실제 계정 분리, 서비스 전 시제품 가능 | 암호·로그온·프로세스 수명·비밀 보관 관리 필요. 임의 runas 명령으로 배포하지 않음 |
| 전용 가상 계정 Windows 서비스 | 계정/수명/배포 관리 가능, 일반 사용자와 ACL 분리 | 관리자 설치·SCM/IPC/코드 보호 필요. 권장 후보 |
| LocalService + 서비스 SID 제한 | 광범위한 시스템 권한을 피할 수 있음 | 공유 계정과 restricted SID 접근 검사·서비스 간 격리의 추가 검증 필요. 후순위 대안 |
| LocalSystem 서비스 | 설치 예제가 많음 | 침해 시 영향이 큼. 기본안에서 제외 |
| 별도 VM/호스트/저장 서버 | 더 큰 격리 가능 | 비용·연동 변경량 큼. 현재 최소안에 포함하지 않음 |

가상 계정은 네트워크 신원 사용 가능성이 전혀 없는 계정이라고 가정하지 않는다.
서비스에는 외부 통신 코드를 두지 않고, 향후 필요하면 별도 승인된 송신 차단 정책을
검증한다. 이번에는 방화벽·네트워크·WSB를 변경하지 않는다.

## 4. 저장소 구조와 NTFS ACL

보호 데이터 예시 구조:

```text
Online/                         # 보호된 신뢰 anchor, U는 직접 접근하지 않음
  control/                      # 서비스 설정, 배포/마이그레이션 세대, 감사·요청 기록
  active-domain/                # 현재 코드의 domain root
    .online-execution-domain.json
    .online-execution.lock
    approval/approvals.json
    ledger/cost_ledger.json
    run/online_runs.json
    coordinator/online_cost_coordination.json
    execution/executions.sqlite3
    execution/executions.sqlite3-journal  # 있을 때만
  staging/                      # 승인된 import/backup 임시 영역
```

5개 role 디렉터리는 서로 겹치지 않는다. SQLite 전용 디렉터리에 서비스 로그나
ACL manifest를 넣지 않는다. 현재 `_paths()`는 DB와 rollback journal 외 파일을 거부한다.
제어 기록·IPC 감사 기록은 별도 control 디렉터리에 둔다. 운영 root를 JOBS_ROOT로
자동 추론하거나 전역 JOBS_ROOT를 바꾸지 않는다.

### 권한 행렬: 최종 ACE/SDDL은 시제품에서 확정

| 객체 | Writer W | 일반 사용자/클라이언트 U | 설치·복구 관리자 / SYSTEM |
| --- | --- | --- | --- |
| 서비스 코드·Python·DLL·설정 | 읽기/실행만 | 필요하면 읽기/실행, 수정·교체 불가 | 설치/업데이트 관리 |
| 보호 anchor와 교체 가능한 모든 부모 | 필요한 탐색/읽기 | 삭제·자식 삭제·이름 변경·파일/하위 디렉터리 생성 불가 | 소유자/ACL 관리 |
| role 디렉터리 | 조회·탐색·파일 생성 및 정상 게시에 필요한 권한 | 데이터 직접 접근은 기본 거부; 상태 조회는 IPC | 관리·승인된 복구 |
| JSON, DB, journal, lock, 전용 temp | 필요한 읽기/쓰기; 게시 파일에는 삭제/교체 권한 | 읽기/쓰기/삭제/교체/ACL 변경 권한 없음 | 관리·복구 |
| domain manifest | 정상 운영은 읽기만; bootstrap은 승인된 별도 단계 | 직접 접근 없음 | 승인된 초기화·변경 |
| 감사/백업/마이그레이션 기록 | 역할별 필요한 최소 권한 | 직접 수정 없음 | 승인된 감사·복구 |

설치 관리 주체가 보호 root와 코드의 소유자를 관리한다. 사용자 U나 CREATOR OWNER를
통해 U에게 권리가 돌아오지 않도록 한다. root·manifest·lock·각 파일/하위 디렉터리의
소유자, DACL 보호 상태, 상속 ACE를 개별 확인한다. 새 temp/journal에도 보호된 ACL이
실제로 적용되는지 확인한다. W가 새로 만든 파일의 소유자가 W가 되는 경우를 고려하며,
ACE에서 WRITE_DAC/WRITE_OWNER를 빼는 것만으로 소유자의 모든 권한을 제거했다고
주장하지 않는다. 서비스 신원 자체의 악성 코드는 이 설계의 신뢰 경계 밖이다.

기존 broad Users/Authenticated Users/Everyone 쓰기 ACE가 상속되지 않도록 보호한다.
단, 이 그룹들에 무조건 DENY를 추가하면 W의 토큰에도 적용될 수 있으므로 사용하지
않는다. 허용 주체를 명시하는 보호 DACL을 우선한다. NULL DACL과 빈 DACL을 혼동하지
않으며, 일시적으로 전체 허용한 뒤 조이는 bootstrap도 금지한다.

JSON의 os.replace와 SQLite의 journal 생성/삭제에 필요한 파일·부모 권한은 허용하되,
W가 보호 anchor 자체를 지울 권한까지 불필요하게 부여하지 않는다. 일반적인 Modify
문자열을 root 전체에 일괄 적용하지 않고 root와 자식 객체 권한을 구분한다.
특히 자식 DELETE 거부만으로 충분하지 않다. 부모의 FILE_DELETE_CHILD로 교체할 수
있으므로 교체 가능한 전체 조상 경로의 유효 권한을 함께 확인한다.

## 5. SQLite 본체·저널·WAL·SHM

현행 설정은 DELETE rollback journal, synchronous=EXTRA다. 이 설정을 그대로 유지한다.
W는 DB 수정 외에도 같은 디렉터리의 journal 생성/읽기/쓰기/삭제, JSON용 temp 게시와
lock 사용에 필요한 권한이 있어야 한다. U는 본체뿐 아니라 이 객체들 및 부모를 수정할
수 없어야 한다. 클라이언트가 DB를 read-only로 직접 여는 방식도 기본안에서는 제공하지
않는다. hot-journal 복구나 파일 핸들 공유 문제가 있으므로 조회도 서비스가 수행한다.

WAL은 이번 설계에서 활성화하지 않는다. `executions.sqlite3-wal`/`-shm`이 발견되면
현재 strict 경로·journal 정책과 충돌하므로 서비스 시작을 거부하고 조사한다. 임의로
삭제하거나 DELETE 모드로 강제 변환하지 않는다. 향후 WAL을 채택하려면 두 파일의
ACL, 공유 메모리·체크포인트·백업·복구·동시 reader를 함께 설계하고 별도 승인받는다.

서비스 시작 시 소유권/ACL/경로를 먼저 확인하고 그 뒤 Store를 연다. 기존 DB가 없거나
손상됐다고 빈 DB로 대체하지 않는다. 초기화는 명시적 bootstrap에서만 허용한다.
저널은 SQLite의 정상 복구와 기존 Barrier-owned 경로로 처리하고 수동 삭제하지 않는다.

## 6. 로컬 IPC 인증·권한

1차 후보는 local named pipe다. 예시 endpoint `\\.\pipe\SunnyAIReelsWriter.v1`은 아직
생성하지 않았다. TCP/HTTP/SMB 원격 접속이나 네트워크 fallback은 제공하지 않는다.
서버는 PIPE_REJECT_REMOTE_CLIENTS와 최초 서버 인스턴스 보호를 요구한다. 이름 선점이
발견되면 실패하며 임의 다른 이름이나 무인증 endpoint로 전환하지 않는다.

### 연결 신원 확인

- 명시적 pipe DACL: W와 승인된 로컬 클라이언트 SID/그룹만 연결 가능. 익명·원격·기타
  계정은 거부한다. 계정 이름 문자열이 아니라 OS에서 해석한 SID를 사용한다.
- 클라이언트에는 통신에 필요한 구체적 읽기/쓰기 권한만 준다. GENERIC_WRITE를
  무작정 부여하지 않는다. named pipe의 FILE_CREATE_PIPE_INSTANCE 권한이 다른 파일
  권한 비트와 겹치는 점을 검토하고, U가 서버 인스턴스를 만들 수 없음을 실측한다.
  필요한 SYNCHRONIZE 등 상세 마스크는 실제 API와 함께 확정한다.
- 서버는 연결된 클라이언트의 실제 Windows 토큰을 확인한다. 식별에 필요한 최소
  impersonation/SQOS를 검증하고, SID·로그온 SID·세션·토큰 상태를 확인한다.
  JSON 안의 username/SID/PID는 인증 근거로 사용하지 않는다.
- impersonation은 식별에만 한정한다. finally에서 RevertToSelf를 보장하고 저장 I/O는
  W의 정상 토큰으로 수행한다. 토큰 조회/복귀 실패는 요청 거부 또는 서비스 격리다.
- 클라이언트도 SCM이 보고한 서비스 PID/생성 시각·보호된 실행 이미지·서비스 토큰을
  묶어 서버를 확인한다. PID만으로 인증하지 않는다. 제한된 프로세스/토큰 조회 권한을
  제공해야 한다면 그 범위를 검증하고, 메모리 쓰기·원격 스레드·핸들 복제·토큰 복제
  권한은 제공하지 않는다. 확인 불가 시 연결을 거부한다.
- 로컬 상호 인증과 토큰 확인이 Python/대상 Windows에서 안전하게 구현되지 않으면
  인증된 Windows local RPC(ncalrpc 등)를 대안으로 검토한다. AD/Kerberos나 외부
  네트워크가 가용하다고 가정하지 않으며, 무인증 named pipe로 타협하지 않는다.

### 동일 사용자 악성 클라이언트에 대한 정직한 한계

pipe ACL에 U를 허용하면 악성 U 프로세스도 연결할 수 있다. SID·PID·실행 파일 해시·
공유 비밀만으로 같은 계정의 공식 UI와 악성 프로그램을 완전히 구분한다고 주장하지
않는다. U가 읽을 수 있는 토큰 파일이나 DPAPI-current-user 비밀만으로 이 문제를
해결하지 않는다. 세션 제한은 범위 축소일 뿐 같은 세션의 악성 프로세스 차단 증명이 아니다.

따라서 IPC는 파일 쓰기 대행이 아니라 제한된 작업 API여야 한다.

| 초기 명령 후보 | 서비스가 강제할 계약 |
| --- | --- |
| read_status / inspect | 요청자별 프로젝트·작업 범위, 민감한 경로·자료를 제외한 DTO |
| prepare_internal | 최신 승인·revision·사양·프로젝트 검증 후 기존 prepare 의미 유지 |
| execute_internal | 명시적 내부 검증 범위에서 기존 Controller 호출만; 소비는 외부 제출 권한이 아님 |
| recover_internal | 기존 기록 조회·조정만, 불명확/소비된 시도의 재소비·재제출 금지 |

금지 명령: SQL 실행, 파일 경로 지정·업로드, Store 문서 통째 교체, 임의 state/revision
설정, 승인 생성·확대, 무조건 비용 release/settle, 임의 프로그램·Page/evaluate 실행,
외부 submit. 클라이언트 입력의 경로·통화·한도·사양 해시를 신뢰하지 않는다.

승인 발급/철회 권한은 일반 클라이언트의 실행 요청 권한과 분리한다. 서비스가 기존
ApprovalStore를 소유한다는 사실만으로 인간 승인이 증명되지 않는다. 승인 발급 주체는
별도 관리 신원 또는 검증 가능한 발급 체계로 설계해야 한다. U가 자기 승인·비용 한도를
임의로 늘리는 IPC는 제공하지 않는다. 일반 U의 취소 요청도 승인 발급 권한으로 확장하지
않고 별도의 축소 전용 동작으로 다룬다. 이 승인 발급 설계도 구현 전 승인 대상이다.

프로토콜 버전·최대 크기·스키마·중복 키·요청 속도·동시 요청 수·시간 제한을 고정한다.
서버가 등록된 불변 logical_job_id/job_id/plan_id/attempt_id와 요청 내용 해시를 대조한다.
새 request_id만으로 새 시도를 허용하지 않는다. 응답 유실 시 먼저 inspect하고 기존
식별자로만 조정한다. 향후 변경 명령의 request_id/내용 해시/응답 상태를 보호된 control
기록에 남기는 방안을 구현한다. 이것을 다섯 Store와의 단일 원자 커밋으로 주장하지 않는다.

## 7. 링크·교체·구버전 방어

| 공격 | 권장 구조의 방어 / 한계 |
| --- | --- |
| U의 직접 SQLite UPDATE | W 전용 파일·디렉터리 DACL로 open/write 거부를 목표로 함. 현재는 미구현 |
| U의 os.replace/rename/delete | 본체 및 부모의 생성·DELETE·DELETE_CHILD 권한을 제거. 전체 조상 경로 확인 필요 |
| symlink/Junction으로 경로 변경 | U가 보호 부모를 수정할 수 없게 하고 reparse point를 거부. 단순 resolve/lstat만으로 TOCTOU 해결했다고 주장하지 않음 |
| hardlink 별칭 | 기존 alias/다중 링크 거부, 복사 시 파일 ID 독립성 확인. 새 별칭이 만들어져도 inode의 ACL이 쓰기를 허용해서는 안 됨. 링크 생성 거부 자체는 Windows 빌드별 실측 필요 |
| 디렉터리 전체 교체 | 보호 anchor와 부모 ACL, 디렉터리 ID/볼륨 확인. 부모가 사용자 교체 가능하면 배포 거부 |
| 서비스 코드·Python/DLL 교체 | 관리 신원만 배포 가능, 사용자 경로 로딩 금지, 서비스/설정 변경 권한 제한 |
| pipe 서버 이름 선점 | 최초 인스턴스 검사·상호 신원 확인·클라이언트 서버 생성 권한 제거. 실패 시 중단 |
| 같은 U의 악성 IPC 요청 | 연결 가능성이 남음. 최소 작업 API·승인 범위·CAS·단일 소비로 통제. U가 허용받은 작업의 악용/DoS까지 완전히 구분하지 못함 |
| 구버전 U 바이너리의 raw 쓰기 | 새 보호 파일에 대한 OS 쓰기 거부. 새 API를 사용한다면 프로토콜/내용 계약도 검사 |
| 이미 열려 있는 쓰기 핸들 | ACL 변경만으로 철회된다고 가정 금지. cutover 전 정지·핸들 종료 및 새 파일로의 독립 복사가 필요 |
| W 신원 자체의 악성 프로그램·취약 서비스 | 이 신원은 쓰기 가능. 같은 신원에서 임의 코드를 실행시키지 않아야 함. 서비스 침해는 보장 범위 밖 |
| 관리자/SYSTEM/커널/백업복원 권한 공격자 | 차단 보장 안 함. DACL/소유자/디스크/서비스 변경 가능 |
| 전체 신뢰 저장소를 포함한 관리자 복원·일괄 롤백 | 로컬 hash만으로 최신성 증명 불가. 독립 신뢰 anchor/외부 접수 증거와 수동 검토가 필요 |

경로 점검 후보는 GetNamedSecurityInfo/GetSecurityInfo, CreateFileW의 디렉터리·reparse
조회 옵션, GetFileInformationByHandleEx의 파일/디렉터리 ID·링크 수 확인이다. 중요한
디렉터리 핸들의 FILE_SHARE_DELETE 제한을 검토하되 SQLite·정상 게시와의 호환성을
실측한다. Python pathlib만으로 native handle-relative open을 완성했다고 주장하지 않는다.
실제 보호는 우선 수정 불가능한 부모와 신원 분리다.

JSON 정상 게시에서는 파일 ID가 바뀌므로 모든 JSON 파일 ID를 영구 고정하지 않는다.
보호 부모의 ID·새 파일 ACL/소유자·불변 이력·revision을 검증한다. DB/도메인 교체는
마이그레이션·복구 전용 절차로 구분한다. 서비스 manifest나 SHA-256만으로 권한을
증명하지 않는다.

구버전 U 프로세스뿐 아니라 이전 W 서비스와 그 자식도 cutover 전에 종료 확인한다.
SCM 서비스 DACL은 일반 U에게 SERVICE_CHANGE_CONFIG, DELETE, WRITE_DAC/OWNER,
불필요한 시작/중지 제어를 주지 않는다. 서비스 프로세스·토큰의 메모리 쓰기/복제 권한도
검토한다. Job object 등 서비스가 소유한 자식의 수명 관리만 설계하며 다른 시스템
프로세스나 WMI/CIM 서비스를 강제 종료하지 않는다.

## 8. ACL 변경 전후 검증 계획 — 이번에는 실행하지 않음

1. 별도 승인 후 합성 데이터만 있는 staging을 관리자 주체로 만든다. 사용자 소유 TEMP
   안에서 현재 사용자만 시험하는 방식으로 실제 서비스 경계를 검증했다고 주장하지 않는다.
2. 변경 전·후 전체 조상/role/파일/새 temp·journal의 owner SID, DACL, 상속, reparse,
   링크 수, 파일 ID를 기록한다. Get-Acl/SDDL 및 icacls /verify는 구조 확인에 사용하며
   실제 유효 권한을 증명하는 단독 근거로 사용하지 않는다.
3. 실제 W 서비스 토큰과 비관리 U 토큰, 허용되지 않은 다른 계정 토큰으로 AuthzAccessCheck
   또는 AccessCheck를 수행한다. enabled/deny-only/restricted SID, 서비스 SID, 무결성
   수준, 권한을 포함한다. 계정 이름만 바꾼 문자열 모사를 사용하지 않는다.
4. 실제 open/create/overwrite/rename/delete/replace/하위 디렉터리 생성/ACL 변경/SQLite
   mode=rw를 각각 시도한다. U에서는 OS 접근 거부와 실제 파일 bytes/revision 불변을
   확인한다. DB lock busy나 Store의 ValueError만으로 ACL 차단이라고 판정하지 않는다.
5. W에서는 정상 JSON 원자 게시, journal 생성/삭제, DB 커밋·롤백·hot-journal 복구가
   가능해야 한다. 새로 생성된 객체에도 같은 보호가 유지되는지 확인한다.
6. 클라이언트 pipe 연결 허용과 권한 없는 계정 거부, 서버 인스턴스 생성 거부, 서버
   이름 선점·PID 재사용·잘못된 세션·잘못된 프로토콜·과대 요청·직접 SQL 요청을 검사한다.
7. 서비스·저장소·설정·프로세스·토큰 권한 조회나 변경이 실패하면 READY를 내지 않는다.
   read-only 공개 모드로 자동 전환하거나 Everyone 쓰기를 추가하지 않는다.
8. 현재 U와 W를 실제로 구분할 수 없는 환경이면 해당 항목은 미검증이다. 관리자가
   가능한 동작을 비관리자 보장 범위로 혼동하지 않는다.

검증 코드는 실패를 숨기지 않고 OS 오류, 요청 접근 마스크, 실제 토큰 SID/권한,
전후 bytes/revision, 서비스 PID/설정, 종료 코드를 구조화해 남겨야 한다. 민감한 자료나
전체 토큰 비밀을 수집하지 않는다. 실제 변경 명령/SDDL은 검증된 구체 SID·경로·API가
결정된 뒤 별도 승인한다. 이 문서에는 즉시 실행할 서비스 설치/ACL 변경 명령을 넣지 않는다.

## 9. 마이그레이션과 복구

### 권장 단계

1. 우선 합성 신규 도메인으로 서비스/ACL/IPC만 검증한다. 기존 상태는 이동·재초기화하지
   않는다. Fake/Offline의 JOBS_ROOT·프로필·설정은 유지한다.
2. 관리자 승인 하에 W/보호 배포/SCM/IPC/데이터 anchor를 준비하고 ACL 유효 권한을
   먼저 검증한다. 사용자 수정 가능한 소스/프로필/임시 경로를 서비스가 로드하지 않게 한다.
3. 실제 이관 전 모든 관련 구형 Writer를 정지하고 신규 요청을 거부한다. 이미 열린 파일
   핸들을 확인한다. 새 ACL이 기존 핸들의 쓰기 권한을 소급 철회한다고 가정하지 않는다.
4. 5개 Store와 domain manifest·비용·소비 이력의 일관된 정지 시점 사본을 만든다.
   live SQLite DB 본체만 복사하거나 journal을 버리지 않는다. 현재 원본과 사본의 해시·
   식별자·revision·소비 수를 기록하고 독립 파일/링크 수를 검증한다.
5. 새 보호 staging으로 가져온 뒤 기존 검증기와 교차 Store 연결을 검사한다. 이전에
   쓰기 가능한 신원에서 확보한 일관된 사본도 인간 승인·최신성의 증명은 아니며 운영자
   검토가 필요하다. consumed/unknown 비용·시도를 미소비·released로 되돌리지 않는다.
6. 아래 경로 바인딩 문제를 처리하는 명시적 importer를 별도 설계·승인한다. 아직 없다.
   경로를 검색/치환하고 해시를 다시 쓰는 임의 스크립트로 이관하지 않는다.
7. 관리자 승인된 active-generation 포인터로 cutover하고 U의 새 보호 경로 raw 쓰기
   거부를 검증한다. 구형 저장소는 활성 경로로 재사용하지 않으며 필요 시 보호된 사본을
   보존한다. 구형 경로/핸들로 쓴 데이터가 새 활성 상태에 반영되지 않아야 한다.
8. 서비스 재시작, 응답 유실, 동시 요청·승인 철회, 중간 commit, 구버전 접근 검증 후에도
   외부 실행은 false다. 실제 Online 연결은 별도 단계로 남긴다.

### 현재 모델 때문에 단순 파일 복사가 안 되는 이유

- domain manifest의 role 경로는 절대 경로이며 도메인 ID도 연결 식별자다.
- Coordinator `_config`는 Run/Ledger/Approval 절대 경로를 저장한다.
- Controller의 reservation_reference는 domain_id·ledger_directory·job/binding을 해시한다.
- ExecutionBinding은 이 참조와 승인·사양·attempt를 불변 필드로 보존한다.
- ExecutionStore.register는 consumed 또는 recovery_required import를 거부한다.
  RunStore.register도 prepared/revision=1만 허용하므로 복원 API로 사용할 수 없다.

따라서 새 도메인으로 이동할 경우 이전/새 도메인과 참조의 명시적 매핑·감사 증거 및
소비·비용·revision 보존 정책이 필요하다. logical_job_id/online_job_id/plan_id/attempt를
새 값으로 만들어 중복 방지를 잃지 않는다. 과거 기록은 수정 없이 보호 archive에 남기고,
필요한 해석 계층/버전 마이그레이션은 별도 작업으로 승인한다. 현재 불변 모델을 몰래
완화하지 않는다. 구현 전에는 기존 실제 상태의 자동 이관을 금지한다.

### 장애 대응

| 장애 | 처리 |
| --- | --- |
| 서비스 시작·ACL 검사 실패 | READY 없음, 클라이언트 직접 Store fallback 없음 |
| 비정상 종료·SQLite hot journal | W가 보호 경로·Barrier 확인 후 기존 SQLite 복구; 수동 journal 삭제 금지 |
| JSON/SQLite 일부만 commit | 현재 상태를 inspect·교차 검증, 기존 Controller 복구 계약 사용. 다중 Store 원자성 주장 금지 |
| 커밋 후 응답 유실 | 동일 작업·사양·attempt로 inspect, 새 시도 생성/자동 재소비 금지 |
| consumed 또는 submitted_unknown | 외부 제출 없음, 원격 증거가 필요한 미래 단계는 수동 검토. 비용 불명확 예약 유지 |
| DB/JSON 손상·연결 불일치 | 격리·수동 복구, 빈 저장소/이전 유효 JSON으로 자동 대체 금지 |
| 백업 복원·배포 롤백 | 별도 관리 승인, 정지·보호 staging·세대/소비/비용 검증. 오래된 상태의 자동 활성화 금지 |

전원 장애·디스크 컨트롤러의 내구성은 프로세스 종료 테스트와 구분한다. 관리자에게
전체 백업 세대까지 되돌릴 권한이 있으면 로컬 파일만으로 이를 완전히 탐지한다고
주장하지 않는다. 독립 신뢰 anchor와 서비스 접수 증거는 향후 별도 설계다.

## 10. 향후 구현 범위와 승인 항목

최소 구현 순서: (a) 보호 경로·W 신원·실효 ACL 합성 시제품, (b) 읽기 전용 인증 IPC,
(c) 기존 Controller를 호출하는 내부 prepare/consume/inspect/recover IPC,
(d) 장애·구버전·원시 접근 검증, (e) 필요할 때만 별도 이관 도구다.
기존 Store/모델을 원격 proxy로 바꾸거나 Fake Engine의 정확한 타입 검사를 우회하지 않는다.

후보 신규 모듈은 서비스 host, Windows 보안/IPC 구현, 명령별 client DTO, 별도 Windows
통합 테스트다. 현재 Store 코드는 서비스 내부에서 우선 그대로 재사용한다. client CLI,
배포 패키지, 보호 root 설정 및 필요 시 importer는 별도 변경 범위로 승인한다.

구현 전 필요한 사용자 승인:

- [ ] 적용 환경: 별도 시험 VM/호스트 또는 기존 Sandbox 중 선택. 계정·관리 권한 확보
  가능 여부를 확인하되 WSB 변경은 별도 승인 없이는 하지 않음.
- [ ] 전용 서비스 이름·계정/SID·필요 로그온 권한·SCM/프로세스/토큰 보안 설정.
- [ ] 보호된 코드·Python·데이터 위치 및 AGENTS.md의 프로젝트 외 배포 경로 예외.
- [ ] 정확한 대상 경로와 부모에 대한 소유자/DACL/상속 변경·사전 백업·검증·복구 계획.
- [ ] 추가 서비스 wrapper/Windows API 패키지·서명/배포 도구 설치가 필요하면 해당 설치.
- [ ] IPC 허용 SID/그룹·세션·프로젝트 범위와 승인 발급/철회 권한 주체의 분리.
- [ ] 기존 Writer 정지·유지보수 시간·핸들 확인 및 실제 데이터 복사/보호/보존 범위.
- [ ] 합성 데이터 기반 실제 서비스/ACL/IPC/강제 종료 검증 실행 범위.
- [ ] 실제 상태를 이관할 필요가 있을 때만 전용 importer·참조 매핑·감사 승인.

어떤 승인도 Flow/Runway 로그인, 브라우저, 외부 요청, 사용자 미디어 전송, 유료 생성,
외부 제출 권한을 포함하지 않는다. 이번 문서 작성 자체도 설치·ACL 변경 승인이 아니다.

## 11. 근거와 미검증 상태

근거는 현재 소스의 Barrier/Store/Controller 계약, 기존 감사 문서와 사용자가 제공한
Sandbox 노출 결과다. Windows 공식 웹 문서·현재 OS 토큰/SCM·실제 ACL·pipe·별도 계정은
이번에 조사 실행하지 않았다. Windows API 이름은 구현 후보이며 다음 시제품에서
해당 Windows 빌드의 지원·권한·예외·효과를 확인해야 한다.

실제 검증 전에는 표의 방어 목표를 이미 달성한 보장으로 보고하지 않는다. 계정/서비스를
추가할 수 없는 현재 Sandbox라면 시험 환경 제약으로 분류하고 다른 승인된 시험 환경을
선택한다. 관리 권한을 임의 상승하거나 보안 설정을 완화해서 통과시키지 않는다.
