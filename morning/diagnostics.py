"""Human-readable diagnostics without credentials, cell contents, or browser form values."""
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import re
import time
import traceback
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

_context = ContextVar('diagnostic_context', default={})

ADVICE = {
    "REVENUE_TARGET_CHANGED_PENDING": ("이전 X:Z 위치의 쓰기 완료 여부가 확정되지 않아 새 AB:AD 위치로 자동 이전하지 않았습니다.", "이전 반영의 실제 결과와 실행 이력을 확인해야 합니다. 임의로 중복 반영하지 마세요."),
    "TIMESTAMP_MERGE_MISMATCH": ("메인 완료 시각 위치가 예상한 병합 영역과 다릅니다. 제목이나 다른 셀을 덮어쓰지 않도록 기록을 중단했습니다.", "완료 시각의 병합 영역을 확인하세요. AD2:AG4와 AD3:AG4를 지원하며, 다른 위치라면 설정·코드 조정이 필요합니다."),
    "WING_SALES_SCREEN_NOT_READY": ("쿠팡 판매 분석 제목이 제한 시간 내 나타나지 않았고 새로고침 후에도 준비되지 않았습니다. 다운로드 요청은 아직 실행하지 않았습니다.", "브라우저 보기에서 판매 분석 화면·인증·사이트 상태를 확인하고 실패 지점부터 계속을 실행하세요."),
    "KEEPER_STATUS_WRITE_FAILED": ("Windows에서 상태 파일 교체를 거부했습니다. 파일이 사용 중이거나 쓰기 권한이 제한됐을 수 있습니다. 로그인 유지 작업은 계속 진행합니다.", "일시적 잠금은 자동으로 다시 저장합니다. 반복되면 실행 중인 구버전 MRA와 파일 확인 프로그램을 닫고 해당 폴더의 쓰기 권한·보안 프로그램 차단 기록을 확인하세요."),
    'DEPENDENCY_BLOCKED': ('앞선 필수 작업이 완료되지 않아 후속 반영을 보류했습니다.', '이 작업보다 먼저 기록된 실패 작업을 해결한 뒤 재개하세요.'),
    'DOWNLOAD_UNCERTAIN': ('다운로드 완료를 제한 시간 안에 확인하지 못했습니다. 로그인 만료·팝업·사이트 지연 여부는 아래 화면 상태를 확인하세요.', '브라우저 보기로 해당 계정을 확인한 뒤 실패 지점부터 계속을 실행하세요. 파일이 이미 생성됐는지도 확인하세요.'),
    'SOURCE_MISSING': ('필요한 원본 파일이 없습니다. 앞선 수집 실패의 영향일 수 있습니다.', '같은 계정의 앞선 다운로드 오류를 먼저 해결하고 실패 지점부터 계속을 실행하세요.'),
    'REVENUE_SOURCE_MISSING': ('매출관리 집계에 필요한 원본 파일이 없습니다.', '해당 계정의 수집 결과를 확인하고 실패 지점부터 계속을 실행하세요.'),
    'INCOMPLETE_INVENTORY': ('두 계정의 재고 파일이 모두 확보되지 않아 통합 재고 반영을 보류했습니다.', '실패한 계정의 재고 다운로드를 완료한 뒤 다시 실행하세요.'),
    'GOOGLE_READ_FAILED': ('Google 시트 조회가 실패했습니다. 아래 Google 조회 실패의 HTTP 상태와 예외 종류를 확인하세요.', '403은 공유·API 권한, 404는 문서 접근·문서 ID, 429는 호출 한도, 5xx·시간 초과는 통신·서버 상태를 확인하세요. 400은 요청 범위·시트 이름을 확인하세요.'),
    'GOOGLE_AUTH_OR_ACCESS_FAILED': ('Google 인증 또는 문서 연결에 실패했습니다.', '연결 확인을 실행하고 Google 인증 등록 및 대상 문서 편집 권한을 확인하세요.'),
    'GOOGLE_WRITE_FAILED': ('Google 시트 쓰기 요청이 실패했습니다. 반영 여부 확인이 필요합니다.', '시트를 확인한 뒤 실패 지점부터 계속을 사용하세요. 강제 테스트는 기존 데이터를 덮어씁니다.'),
    'AUTO_LOGIN_REQUIRES_ATTENTION': ('자동 로그인 제출 후 정상 로그인 완료를 확인하지 못했습니다.', '해당 계정 버튼으로 화면을 열어 추가 인증·로그인 오류를 확인하세요.'),
    'AUTH_MANUAL_REQUIRED': ('로그인 상태를 확인하지 못했습니다.', '해당 계정 로그인 화면에서 인증을 완료하세요.'),
    'PLAYAUTO_DATE_FILTER_NOT_VISIBLE': ('주문 화면의 날짜 필터를 찾지 못했습니다.', '브라우저 보기에서 안내 팝업·주문 화면·검색 조건을 확인하세요.'),
    'REVENUE_TRIAL_RULES_PENDING': ('체험단 매출 집계 기준이 아직 설정되지 않았습니다.', '체험단 집계 기준을 확정해야 연결할 수 있습니다. 수집 오류와는 별개입니다.'),
}


def clean(value, limit=1200):
    value = str(value)
    value = re.sub(r'-----BEGIN[^-]*PRIVATE KEY-----.*?-----END[^-]*PRIVATE KEY-----', '[비밀키 숨김]', value, flags=re.S)
    value = re.sub(r'AIza[A-Za-z0-9_-]+', '[API 키 숨김]', value)
    value = re.sub(r'(?i)(Bearer\s+)[^\s,;]+', r'\1[숨김]', value)
    value = re.sub(r'(?i)((?:password|passwd|access_token|refresh_token|id_token|api_key|client_secret|private_key)\s*[\"\x27]?\s*[:=]\s*[\"\x27]?)[^\s,;\"\x27]+', r'\1[숨김]', value)
    value = re.sub(r'https?://[^\s\"<>]+', lambda m: safe_url(m.group()), value)
    return value[:limit]


def safe_url(value):
    try:
        parsed = urlsplit(str(value))
        return f'{parsed.scheme}://{parsed.hostname or ""}{parsed.path}'
    except Exception:
        return '[URL 읽기 실패]'


def set_context(**fields):
    _context.set({**_context.get(), **fields})


@contextmanager
def context(**fields):
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def event(title, **fields):
    # Never fail business operations because diagnostic output is unavailable.
    try:
        data = {**_context.get(), **fields}
        text = ' | '.join(f'{key}={clean(value)}' for key, value in data.items() if value is not None)
        print(f'[진단] {title}' + (f' | {text}' if text else ''), flush=True)
    except Exception:
        pass


def failure(code, error=None, **fields):
    reason, action = ADVICE.get(code, ('작업이 완료되지 않았습니다. 단계와 예외 정보를 확인하세요.', '해당 단계의 상태를 확인한 뒤 실패 지점부터 계속을 실행하세요.'))
    info = {'오류코드': code, '설명': reason, '다음조치': action, **fields}
    if error is not None:
        info['예외종류'] = type(error).__name__
        chain, current = [], error
        while current is not None and len(chain) < 6:
            chain.append(type(current).__name__)
            current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
        info['예외연결'] = ' > '.join(chain)
        frames = traceback.extract_tb(error.__traceback__)
        info['발생위치'] = ' > '.join(f'{Path(f.filename).name}:{f.lineno}({f.name})' for f in frames[-7:])
        info['OS오류'] = getattr(error, 'winerror', None) or getattr(error, 'errno', None)
        # Do not stringify browser errors: Playwright call logs can contain filled passwords.
    event('작업 실패', **info)


def page_state(page):
    if page is None:
        return {'화면': '브라우저 미사용 또는 열기 전'}
    try:
        if page.is_closed():
            return {'화면': '탭 닫힘'}
        result = {'화면URL': safe_url(page.url)}
        result.update(page.evaluate('''() => {
          const visible=e=>!!e.getClientRects().length;
          const controls=[...document.querySelectorAll('button,input[type=submit],[role=button],a')].filter(visible);
          const labels=controls.map(e=>({text:(e.innerText||e.value||e.getAttribute('aria-label')||'').trim(),disabled:e.disabled||e.getAttribute('aria-disabled')==='true'})).filter(e=>/다운로드|상품별 판매|취소|닫기|다음|로그인|인증/.test(e.text)&&e.text.length<70).slice(0,25);
          const body=document.body?.innerText||'';
          const notices=['추가 인증','본인 인증','인증번호','로그인 정보가','비밀번호가 일치하지','접근이 거부','접근이 제한','잠시 후 다시','요청이 실패','세션이 만료','로그인이 필요'].filter(t=>body.includes(t));
          return {감지안내:notices,로그인입력화면:[...document.querySelectorAll('input[type=password]')].some(visible),대화상자수:[...document.querySelectorAll('[role=dialog],dialog')].filter(visible).length,관련버튼:labels};
        }'''))
        return result
    except Exception as error:
        return {'화면진단실패': type(error).__name__}


@contextmanager
def operation(title, **fields):
    started = time.monotonic()
    with context(**fields):
        event(title + ' 시작')
        try:
            yield
        except Exception:
            event(title + ' 종료', 결과='실패', 경과초=round(time.monotonic()-started, 2))
            raise
        else:
            event(title + ' 종료', 결과='완료', 경과초=round(time.monotonic()-started, 2))


def google_failure(code, error, **fields):
    import json
    status = getattr(getattr(error, "resp", None), "status", None)
    details = {}
    # HttpError content is parsed selectively; request bodies and headers are never logged.
    try:
        content = json.loads(error.content)
        api_error = content.get("error", {})
        details["Google상태"] = api_error.get("status")
        details["Google사유"] = [e.get("reason") for e in api_error.get("errors", []) if isinstance(e, dict)]
        if fields.get("작업") != "쓰기":
            details["Google메시지"] = api_error.get("message", "")[:600]
    except Exception:
        pass
    failure(code, error, HTTP상태=status, **details, **fields)
