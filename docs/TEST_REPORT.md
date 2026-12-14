# MRA 1.2.0 검증 결과

2026-12-14 Windows x64 환경에서 실제 MRA 배포 EXE와 공식 UniversalUpdater 1.0.0 EXE를 사용했다. 개발자의 사용자 데이터·시트는 변경하지 않고 임시 설치 폴더와 별도 MORNING_ROUTINE_HOME에서 수행했다.

## 완료

- 회귀 테스트 62개 통과. 실제 Windows 파일 잠금, 다운로드 시간 초과·503, Google 403, 민감정보 제외, 판매 분석 준비 지연의 한정 재시도 포함.
- 공개 EXE의 Chromium·개인 계정 이전 묶음 미포함 검사 통과.
- Official EXE validates real product config / separate install roots
- Actual packaged MRA GUI starts under official supervisor; IPC activation works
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

## 게시 후 검증

실제 GitHub 서명 매니페스트 다운로드·전체/개별 설치·재실행·공통 EXE 자체 업데이트는 게시 직후 별도 수행해 기록한다.

## 운영 한계

- 이번 검증은 로그인 세션이 없는 격리 환경의 배포·실행·복구 검증이다. 쿠팡/플레이오토의 실제 사이트 상태와 추가 인증까지 보장하지 않는다.
- 12월 14일 믿추 12월 11일 판매는 실제 계정으로 수집만 재실행해 7행 다운로드·검증 완료했다. 시트 쓰기는 실행하지 않았다. 기존 오류는 1.1.7의 판매 분석 제목 대기 시간 초과였다. 그때의 사이트 내부 원인까지 확정하지 않는다.
- 사용자 DB·Google 시트는 파일 롤백 대상이 아니다. 데이터 형식 변경은 이번 릴리스에 없다.
- 실제 운영 Windows 예약 등록·사용자 바탕화면 바로가기 생성은 인수 테스트에서 변경하지 않았다. 설치 스크립트가 기존 예약 실행 경로를 바꾸며 시각은 유지한다.
- 얇은 런처와 최초 설치 스크립트의 갱신은 새 설치 ZIP 재설치로 한다.
