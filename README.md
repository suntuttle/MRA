# MRA · 오전 루틴 자동화

Windows x64용 플레이오토·쿠팡 수집 및 Google Sheets 집계 프로그램입니다. Python/PySide6/Playwright로 개발하며 배포본은 Python 설치 없이 설치된 Chrome을 사용합니다.

- [최신 설치 파일](https://github.com/suntuttle/MRA/releases/latest)
- [사용·설치·업데이트 안내](docs/USER_GUIDE.md)
- [개발·서명·배포 절차](docs/UPDATER_INTEGRATION.md)
- [검증 결과](docs/TEST_REPORT.md)

공개 배포에는 계정·인증키·사용자 자료가 포함되지 않습니다. 기존 Windows 사용자 설정은 유지됩니다.

이 프로젝트는 UniversalUpdater 공식 배포 EXE를 재사용하며 별도 업데이터 엔진을 개발하지 않습니다. 새 PC에서는 설치 ZIP 전체를 풀고 Install.vbs를 실행하세요. 기존 사용자 정보는 설치 폴더 밖 `%LOCALAPPDATA%/MorningRoutineAutomation`에 보관합니다.

개발 환경은 Python 3.12.10이며 `build-dependencies.lock.txt`로 의존성을 설치한 뒤 `python -m unittest discover -s tests -q`, `tools/build_public.ps1`을 실행합니다. CI artifact는 정식 서명 릴리스와 다릅니다.
