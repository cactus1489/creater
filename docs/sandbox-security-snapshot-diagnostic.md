# Sandbox 보안 스냅샷 지연 진단

`config/diagnose_sandbox_security_snapshot.py`는 기존 네트워크 차단 진단과
독립된 읽기 전용 진단 도구다. 기존 코드와 `.wsb`를 변경하지 않는다.
HTTP, HTTPS, TCP 연결, DNS 요청을 시도하지 않으며 네트워크 차단 여부를
판정하지 않는다. `ok=true`는 선택한 진단 단계가 완료됐다는 의미뿐이다.

## Sandbox에서 실행

기존 네트워크 비활성화 설정을 유지한 Sandbox의 PowerShell에서 실행한다.
호스트에서는 실제 진단을 실행하지 않는다. 실행 가드는 Windows와
`USERNAME=WDAGUtilityAccount`를 확인하지만, 이 확인 자체가 신뢰할 수 있는
Sandbox 증명이나 보안 판정은 아니다.

```powershell
& 'C:\Python312\python.exe' -I -S -B 'C:\SunnyAIReels\config\diagnose_sandbox_security_snapshot.py' --snapshot-diagnostics
$LASTEXITCODE
```

프로젝트가 다른 위치로 공유됐다면 스크립트 경로만 실제 읽기 전용 공유
위치에 맞춘다. Python 표준 라이브러리만 사용하므로 site-packages는 필요 없다.
네트워크 연결이나 Sandbox 설정 변경은 필요 없다.

독립 조회가 필요하면 다음과 같이 한 단계만 선택한다.

```powershell
& 'C:\Python312\python.exe' -I -S -B 'C:\SunnyAIReels\config\diagnose_sandbox_security_snapshot.py' --snapshot-diagnostics --stage get_netadapter
& 'C:\Python312\python.exe' -I -S -B 'C:\SunnyAIReels\config\diagnose_sandbox_security_snapshot.py' --snapshot-diagnostics --stage get_netroute
```

## 측정 단계

각 행은 별도의 새 Windows PowerShell 프로세스이며, PID와 종료 코드를
독립적으로 기록한다. `-NoProfile -NonInteractive`와 시스템 PowerShell 경로를
사용한다. 작업 시작·완료 이벤트는 즉시 stdout에 flush한다.

| `stage` | 측정 항목 |
| --- | --- |
| `powershell_startup` | 프로세스 시작부터 진단 코드 준비까지 |
| `netadapter_import` | 시스템 NetAdapter 모듈 로딩 |
| `get_netadapter` | NetAdapter 로딩 후 `Get-NetAdapter -IncludeHidden` 실행 |
| `nettcpip_import` | 시스템 NetTCPIP 모듈 로딩 |
| `get_netroute` | NetTCPIP 로딩 후 `Get-NetRoute -PolicyStore ActiveStore` 실행 |

`create_process_ms`는 Python의 프로세스 생성 호출 시간,
`startup_ms`는 자식이 관찰한 프로세스 시작부터 준비 이벤트까지의 시간이다.
`module_load_ms`와 조회의 `duration_ms`는 각각 Stopwatch로 측정한다.
`worker_elapsed_ms`에는 생성·대기·필요시 종료 확인 시간이 포함된다.
조회 작업은 모듈 로딩 시간을 따로 기록하므로 조회 자체가 시작되지 않은
상태와 조회 중 지연을 구분할 수 있다.

모듈은 SystemRoot 아래 기본 NetAdapter/NetTCPIP manifest를 명시적으로
불러온다. 보안 스냅샷도 단계 기록 보강 후 같은 시스템 manifest를 명시적으로
로딩하지만, 이 독립 도구는 단계마다 새 프로세스를 사용하고 보안 스냅샷은
하나의 프로세스에서 두 모듈과 두 조회를 순서대로 실행한다. 따라서 전체
소요 시간을 단순 합산하거나 같은 실행 조건으로 해석하면 안 된다.
각 프로세스는 독립적이지만 OS/WMI/CIM 캐시는 공유될 수 있으므로 후속
측정은 최초 실행보다 빨라질 수 있다. 결과만으로 원래 장애 원인을 단정하지 않는다.

조회 결과에는 인터페이스 번호·상태 또는 기본 경로 prefix만 저장한다.
MAC 주소, 사용자 파일, 쿠키, 로그인 정보는 수집하지 않는다.

## 제한 시간과 종료 확인

각 프로세스 대기는 15초로 제한한다. 이 시간은 해당 프로세스의 시작 및
모듈 로딩과 조회를 포함하며, 내부 단계마다 새 15초를 부여하지 않는다.
타임아웃이면 생성한 직접 자식의 프로세스 핸들만 종료하고 최대 3초 동안
종료를 확인한다. WMI/CIM 서비스, 제공자, 프로세스 트리를 종료하지 않는다.

`termination.kill_requested`, `confirmed_exited`, `exit_code`, `error`,
`cleanup_wait_error`에 정리 결과를 기록한다. 종료를 확인하지 못하면
`cleanup_failed`로 기록하고 나머지 단계는 `not_run`으로 남긴다.
직접 자식 종료 확인이 WMI/CIM 작업 전체의 취소를 증명하지는 않는다.

5개 프로세스의 대기 예산은 최대 75초, 종료 확인 예산은 최대 15초다.
이는 전체 실행의 엄밀한 90초 상한은 아니다. OS의 프로세스 생성 및
로컬 파일 입출력 지연까지 강제 제한하는 구현은 포함하지 않는다.
무제한 `wait()`나 `communicate()`는 사용하지 않는다.

## 결과와 실패 해석

증거는 새 디렉터리에만 생성한다.

```text
%LOCALAPPDATA%\SunnyAIReels\snapshot_diagnostics\<고유 ID>\diagnostic.json
  <stage>\stdout.log
  <stage>\stderr.log
```

stdout/stderr는 PIPE 대신 파일로 캡처하므로 다른 프로세스의 파이프 EOF를
기다리지 않는다. JSON에는 각 스트림 앞 64 KiB와 잘림 여부를 기록하고,
원본 로그 파일은 별도로 보존한다. 예외 종류, 메시지, PowerShell 오류 ID와
스크립트 스택은 해당 이벤트/로그에서 확인한다.

다음은 **예상 결과의 일부**이며 실제 Sandbox 측정값이 아니다.

```json
{
  "ok": true,
  "code": "SNAPSHOT_DIAGNOSTIC_COMPLETED",
  "diagnostic_only": true,
  "security_verdict": "not_evaluated",
  "network_probe_executed": false
}
```

모든 선택 단계가 정상 완료되면 종료 코드 0이다. 타임아웃, 조회 오류,
불완전한 출력, 정리 실패는 종료 코드 1이며 `ok=false`다.
성공하지 않은 단계의 `result`와 `result_count`는 `null`이다.
`[]`는 조회가 실제로 정상 완료되고 결과가 0개일 때만 사용한다.

`last_observed_phase=module_import`이면 모듈 완료 이벤트를 받지 못한 것이고,
`query`이면 모듈 로딩 이후 조회 완료 이벤트를 받지 못한 것이다.
출력 이전 타임아웃은 `process_startup`으로 남는다. 이는 마지막 관찰 지점이며,
특정 WMI/CIM 내부 원인까지 식별한 것은 아니다.

## 호스트 테스트

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_sandbox_security_snapshot_diagnostic.py -v
```

대역 프로세스와 임시 디렉터리로 시간 측정 필드, 부분 출력, 비정상 종료,
타임아웃 및 종료 확인 실패를 검증한다. 실제 PowerShell 프로세스와 소켓
호출은 테스트에서 차단한다. 실제 Sandbox의 모듈 로딩/조회 시간과 종료
결과는 위 Sandbox 명령을 사용해 별도로 확인해야 한다.
