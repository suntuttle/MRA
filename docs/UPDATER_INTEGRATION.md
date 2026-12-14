# UniversalUpdater 도입·개발·배포 안내

이 프로젝트는 UniversalUpdater 공식 배포 EXE를 재사용하며 별도 업데이터 엔진을 개발하지 않는다.

## 조사 및 배치

MRA는 Python 3.12 / PySide6 / Playwright, Windows x64용 PyInstaller 단일 EXE다. PC에 설치된 Chrome을 사용한다. 원래 이 소스 폴더에는 Git 원격·Actions·Releases가 없었다. 사용자 승인으로 Public `suntuttle/MRA`를 만들었다. GitHub 연결 계정과 로컬 Git credential 계정 모두 suntuttle임을 확인했다. 로컬 제품 작업물과 기존 개인용 EXE는 게시하지 않는다.

설치 구조는 `MRA/Updater/{universal-updater.exe,MRA-Launcher.exe,updater.config.json,updater.scheduled.config.json}`와 `MRA/App/{MRA.exe,version.json,docs/USER_GUIDE.md}`다. 최초 설치 파일에 두 폴더와 Install.vbs/Install.ps1/StartMRA.vbs를 함께 제공한다. 기본 설치 위치는 `%LOCALAPPDATA%/Programs/MRA`다. 사용자 인증·세션·설정·DB·로그·원본 파일은 계속 `%LOCALAPPDATA%/MorningRoutineAutomation`에 둔다. 현재 릴리스는 DB 형식 변경·마이그레이션이 없으며 프로그램 롤백과 업무 데이터 롤백을 혼동하지 않는다.

## 공식 배포와 신뢰

`vendor/updater-version.json`에 검토한 UniversalUpdater 버전·URL·ZIP SHA256·EXE SHA256·서명 공개키를 고정했다. `tools/fetch_updater.py`는 공식 v1.0.0 배포 ZIP을 실제 다운로드하고 SHA256SUMS를 대조한다. 별도로 사용자에게 제공받은 공식 Ed25519 공개키로 공식 매니페스트 서명을 확인하고, 그 매니페스트의 파일 해시와 가져온 EXE가 일치하는지 확인한다. 같은 다운로드의 체크섬만으로 신뢰를 정하지 않는다. 릴리스 태그의 INTEGRATION.md/RELEASE_SPEC.md/SECURITY.md도 검토용 vendor 폴더에 받는다. 공통 EXE와 공통 소스는 수정하지 않는다.

MRA의 공개키와 공통 업데이터 selfUpdate 공개키는 별개다. 소비자 설정은 실제 appId `io.github.suntuttle.mra`, 저장소 `suntuttle/MRA`, 설정 기준 상대 installDir `../App`, restart `MRA.exe --managed`를 사용한다. preserve에는 data/settings/logs/auth/sessions/config.yaml 등이 있다. 다운로드 200MiB, 압축 해제 400MiB, 300파일 한도로 제한한다. selfUpdate는 공식 appId·저장소·키와 Updater 폴더를 가리킨다.

## 실행 계약

WinForms 얇은 런처는 공식 CLI 실행·오류 안내·기존 창으로의 예약 요청만 담당한다. 다운로드·서명 검증·설치·백업·롤백은 전부 공통 EXE가 담당한다. 바탕화면·시작 메뉴·StartMRA.vbs·직접 App/MRA.exe 실행은 공식 `run`으로 연결된다. MRA는 실제 공통 업데이터 조상 프로세스가 있는지 확인한 후 관리 실행과 내부 worker를 허용한다. 단일 EXE의 외부 부트로더까지 고려해 업데이트 시 감독 업데이터 종료를 기다린다.

GUI는 작업 도중 종료·업데이트를 거부한다. 사용자가 업데이트 확인을 선택하면 로그인 유지 프로세스까지 정상 종료하고 외부 런처가 `check`, 승인 후 `update --restart`를 호출한다. 업데이트를 기다리며 앱 종료를 막는 교착은 없다. 실패를 성공으로 처리하지 않고 오류를 표시한 뒤 기존 설치본 `run`을 시도한다. 일반 `run`은 네트워크 확인이 필요 없다.

예약 작업은 런처 `--scheduled`를 호출한다. GUI가 열렸으면 로컬 named pipe로 예약을 전달하고, 외부 사용자 데이터 폴더에 요청을 저장한 뒤 수신을 확인한다. 수집 중이면 대기하고 완료 후 기존 감독 잠금 아래 worker를 실행한다. GUI가 없으면 같은 설치 루트의 별도 scheduled 설정으로 공식 `run`을 사용한다. 추가 인증이나 사이트 차단을 자동으로 해소하지는 못한다. 기존 별도 위치의 구버전 프로그램은 종료해야 하며 설치 프로그램이 기존 MorningRoutineAutomation 예약의 실행 경로를 새 런처로 변경한다.

## 컴포넌트

- app: MRA.exe, version.json. 함께 갱신하는 필수 코드다.
- docs: docs/USER_GUIDE.md. 코드와 독립적인 도움말이며 개별 갱신 가능하다.

사용자 자료·로컬 상태·인증 데이터는 어느 ZIP에도 넣지 않는다. 기존 개인용 EXE의 portable-settings.enc는 공개 빌드가 명시적으로 거부하고, 패키징 시 CArchiveReader로 다시 확인한다. 목록에 없는 파일은 자동 삭제되지 않는다. Updater 폴더의 공통 EXE는 self-update로만 갱신한다. 얇은 런처/초기 설치 스크립트 자체에 변경이 필요하면 새 최초 설치 ZIP을 설치한다.

## 서명키와 백업

MRA 전용 개인키는 `%LOCALAPPDATA%/MRA-ReleaseSigning/mra-ed25519.pem`에 암호화된 PKCS8 Ed25519 PEM으로 둔다. 암호는 Windows Credential Manager의 서비스 `MRA.ReleaseSigning`, 사용자 `suntuttle/MRA`에 보관한다. 개인키·암호를 같은 일반 파일에 두지 않는다. 공개키만 `packaging/updater/mra-public-key.txt`와 설정에 있다. GitHub Secrets에 개인키를 올리지 않았으며 CI에는 서명 권한이 없다.

키 백업은 암호화된 PEM을 별도 보안 저장소에 복사하고, Vault의 암호는 별도 비밀번호 관리자에 안전하게 백업해야 한다. 채팅·명령행·로그·일반 텍스트에 암호를 옮기지 않는다. 다른 Windows PC에서는 기존 Vault 암호가 자동으로 복원되지 않는다. 키와 암호를 모두 복원할 수 없는 경우 새 키로 임의 재서명하지 말고 신뢰할 수 있는 전체 설치본으로 공개키를 교체해야 한다. 현재 자동 외부 백업은 수행하지 않았다.

## 재현 가능한 빌드와 향후 배포

1. Windows x64에서 Python 3.12.10, Chrome을 준비한다. `python -m venv .venv`, `.venv/Scripts/python -m pip install -r build-dependencies.lock.txt`.
2. 별도 디렉터리에 공식 UniversalUpdater v1.0.0 태그 소스를 clone한다. 이 제품 저장소에는 공통 엔진을 복사하지 않는다.
3. `morning/runtime.py`의 VERSION과 `packaging/release.json`의 version을 맞추고 sequence를 이전 릴리스보다 크게 올린다. RELEASE_NOTES와 도움말을 갱신한다.
4. `.venv/Scripts/python -m unittest discover -s tests -q`, `tools/build_public.ps1`. 공개 빌드 스크립트는 계정 이전 묶음 지정 환경변수를 제거하며, managed spec 직접 빌드에서 묶음 지정이 남으면 거부한다. 패키징에서 실제 EXE의 미포함을 다시 검증한다.
5. 서명 PC에서 `.venv/Scripts/python tools/mra_release.py sign --version 1.2.0 --sequence 1 --updater-source <공식 clone 위치> --assets release-assets/1.2.0`. 이 스크립트는 이 제품의 별도 키를 Vault로 해제하고 공식 tools/publish.py를 호출한다. **공식 tools/local_signing.py는 실행하지 않는다.** 암호는 프로세스 환경으로만 전달한다.
6. `SHA256SUMS`를 생성하고 설정·서명·해시·전체/개별 설치·보존·복구·실행 인수 테스트를 격리된 설치 폴더에서 수행한다. 이전 sequence 재사용과 기존 릴리스 덮어쓰기는 거부한다.
7. 공개할 파일을 allowlist로 Git에 추가하고 코드·버전 태그를 push한다. `mra_release.py draft --version ... --assets ...`로 모든 자산을 비공개 draft에 첨부한다. `publish`는 자산 목록·길이·GitHub SHA256이 로컬과 같은지 검사하고 stable로 게시한다.
8. 게시한 실제 GitHub 자산으로 서명 확인·설치·재실행 테스트를 반복한다. 검증 결과는 TEST_REPORT.md에 실제 수행한 항목만 기록한다.

로컬 Git Credential Manager의 인증은 메모리에서만 읽는다. 저장소 URL에는 토큰이 없다. Public 다운로드에는 PAT가 필요 없다. CI는 테스트·비밀 없는 설치 ZIP artifact만 만들고 공식 릴리스를 게시하거나 덮어쓰지 않는다. 무료 GitHub Actions/Release와 로컬 Windows 기능을 사용하며 별도 서버·유료 서비스는 필요 없다.
