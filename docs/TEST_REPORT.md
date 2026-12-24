# MRA 1.2.0 검증 결과

2026-12-14 Windows x64 환경에서 실제 MRA 배포 EXE와 공식 UniversalUpdater 1.0.0 EXE를 사용했다. 개발자의 사용자 데이터·시트는 변경하지 않고 임시 설치 폴더와 별도 MORNING_ROUTINE_HOME에서 수행했다.

## 완료

- 회귀 테스트 62개 통과. 실제 Windows 파일 잠금, 다운로드 시간 초과·503, Google 403, 민감정보 제외, 판매 분석 준비 지연 한정 재시도 포함.
- 공개 EXE의 Chromium·개인 계정 이전 묶음 미포함 검사와 실제 EXE self-test 통과.
- 실제 최초 설치 ZIP 압축 해제, 일반/예약 설정 두 개의 공식 EXE 스키마 검증, 설치·예약·빌드 PowerShell 구문 검사 통과.
- Official EXE validates real product config / separate install roots
- Actual packaged MRA GUI starts under official supervisor; IPC activation works
- Actual Windows launcher activates existing GUI without duplicate process
- Direct raw App EXE relays through the managed launcher
- Duplicate official run is blocked while actual MRA is alive
- Update is blocked by the common lock while actual MRA is alive
- Scheduled IPC reaches existing supervised GUI and worker; missing config fails safely
- Graceful GUI exit releases supervisor lock after child completion
- Actual MRA manifest signature validates and tampered manifest is rejected
- Corrupted MRA ZIP rejected before installed files change
- docs-only update changes only independent help component
- Full real MRA release installs and preserves app data / external user data
- Explicit rollback restores actual previous MRA files
- Replacement failure automatically rolls back real MRA installation
- Next common invocation recovers interrupted actual product transaction

## 실제 게시 후 검증 완료

공개 https://github.com/suntuttle/MRA/releases/tag/v1.2.0 자산으로 무인증 검증했다.

- Official EXE downloads and verifies published GitHub manifest anonymously
- Published GitHub docs-only update through official EXE
- Published GitHub full update through official EXE
- Published update --restart launches actual GUI and holds lock until normal exit
- Official frozen self-update downloads/verifies/commits and preserves MRA config/data

파일 교체 실패와 미완료 복구는 실제 제품 파일·서명 매니페스트로 공통 엔진의 교체/복원 지점에 오류를 주입해 검사했다. 물리 전원 차단 시험은 하지 않았다. 네트워크 단절 후 런처 안내창/기존 실행 폴백은 구현했으나 실제 오프라인 GUI 시험은 하지 않았다.

## CI

최초 GitHub Windows 러너의 단축 TEMP 경로 때문에 합성 테스트 경로 비교가 실패했다. 운영 코드는 이미 경로를 resolve하며, 테스트 fixture도 같은 방식으로 정규화했다. 수정 후 [Windows CI #49192804103](https://github.com/suntuttle/MRA/actions/runs/49192804103)에서 62개 테스트·공개 설치 파일 빌드·artifact 업로드까지 모두 성공했다. 정식 서명 릴리스와 일반 CI artifact는 분리되어 있다.

## 운영 한계

- 이번 검증은 로그인 세션이 없는 격리 환경의 배포·실행·복구 검증이다. 쿠팡/플레이오토의 실제 사이트 상태와 추가 인증까지 보장하지 않는다.
- 12월 14일 믿추 12월 11일 판매는 실제 계정으로 수집만 재실행해 7행 다운로드·검증 완료했다. 시트 쓰기는 실행하지 않았다. 기존 오류는 1.1.7의 판매 분석 제목 대기 시간 초과였다. 그때의 사이트 내부 원인까지 확정하지 않는다.
- 사용자 DB·Google 시트는 파일 롤백 대상이 아니다. 데이터 형식 변경은 이번 릴리스에 없다.
- 실제 운영 Windows 예약 등록·사용자 바탕화면 바로가기 생성은 인수 테스트에서 변경하지 않았다. 설치 스크립트가 기존 예약 실행 경로를 바꾸며 시각은 유지한다.
- 얇은 런처와 최초 설치 스크립트의 갱신은 새 설치 ZIP 재설치로 한다.

## 1.2.1 — 메인 완료 시각 위치

64개 회귀 테스트 통과. 기존 AD2:AG4, 변경된 AD3:AG4 두 레이아웃을 지원하고 큰 제목 영역의 값이 유지되는지 검사했다. 다른 병합 구조는 쓰지 않는 검사도 통과했다. 실제 시트는 메타데이터와 완료 시각 영역을 읽어 AD3:AG4임을 확인했으며, 개발자가 직접 셀을 수정하지 않았다. 새 프로그램에서 정상 루틴의 검증·백업·반영 절차를 사용한다.

1.2.1의 실제 EXE self-test, [Windows CI](https://github.com/suntuttle/MRA/actions/runs/49193591928), GitHub 익명 서명 매니페스트 확인, 실제 1.2.0/sequence 1에서 1.2.1/sequence 2로의 업데이트와 사용자 데이터 보존을 모두 검증했다. 배포 자산은 게시 후 변경하지 않았다.

## 1.2.2 — 제트매출 위치 긴급 변경

67개 테스트 통과. AB=봄날 매출, AC=믿추 매출, AD=판매 건수 합계로 변경했다. 이전 XYZ 성공 이력에서 새 위치 반영 및 반복 실행 중복 방지, 이전 셀 보존, 이전 미완료 쓰기 차단, 새 위치의 충돌 값·수식 보존을 검증했다. 실제 운영 시트는 개발 과정에서 수정하지 않았다.

1.2.2 실제 EXE self-test와 [Windows CI](https://github.com/suntuttle/MRA/actions/runs/51474531936)가 통과했다. GitHub에 게시한 서명 자산으로 실제 1.2.1/sequence 2에서 1.2.2/sequence 3 업데이트 및 사용자 데이터 보존을 검증했다.
