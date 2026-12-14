"""Collect source exports into a process-only run directory."""
import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
import traceback
from urllib.parse import parse_qs, urlencode, urlsplit

import yaml

from .core import PREFIXES, RoutineError, atomic_json, expected_sources, read_export
from .__main__ import load_calendar
from .notice_ai import DISMISS_LABELS, SENSITIVE, is_dismissible_notice, safe_notice_title
from .runner import SEOUL
from .state import RunState
from .runtime import default_config, user_root, resources
from .diagnostics import event, failure, context, operation, page_state, set_context, safe_url


PLAYAUTO = "https://app.playauto.io"
WING = "https://wing.coupang.com"
LANDING = {"playauto": PLAYAUTO + "/#!/home/", "bomnal": WING, "mitchu": WING}
ROUTES = {
    "orders": PLAYAUTO + "/#!/order/shipment/integrated_list",
    "fulfillment": PLAYAUTO + "/#!/order/shipment/fulfillment_order_list",
    "office": PLAYAUTO + "/#!/stock/inventory/list",
    "inventory": WING + "/tenants/rfm-inventory/management/list",
    "sales": WING + "/tenants/business-insight/sales-analysis",
}


def cookie_key(cookie):
    return cookie["name"], cookie["domain"], cookie.get("path", "/"), cookie.get("partitionKey")


def recoverable_cookies(saved, current, now):
    existing = {cookie_key(cookie) for cookie in current}
    return [cookie for cookie in saved
            if cookie_key(cookie) not in existing
            and (cookie.get("expires", -1) <= 0 or cookie["expires"] > now)]


@contextmanager
def site_context(playwright, root, site, channel, headless, persistent, login=False, background=False):
    if channel == "chromium" and (resources() / "chrome-only.flag").exists():
        channel = "chrome"
    if persistent:
        profile = root / "auth" / "profiles" / site / channel
        if not login and not (root / "auth" / f"{site}.dpapi").is_file():
            raise RoutineError("AUTH_MANUAL_REQUIRED")
        context = playwright.chromium.launch_persistent_context(
            str(profile), channel=channel, headless=headless,
            **({"args": ["--window-position=-32000,-32000",
                        "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                        "--disable-backgrounding-occluded-windows"]} if background else {}))
        try:
            if not login:
                state = session_state(root, site)
                restore = recoverable_cookies(
                    state.get("cookies", []), context.cookies(), datetime.now().timestamp())
                if restore:
                    context.add_cookies(restore)
                origins = {
                    origin["origin"]: origin.get("localStorage", [])
                    for origin in state.get("origins", [])
                }
                context.add_init_script(
                    "(() => { const origins = " + json.dumps(origins) + ";"
                    "for (const item of (origins[location.origin] || [])) {"
                    "if (localStorage.getItem(item.name) === null)"
                    "localStorage.setItem(item.name, item.value); } })();")
                restore_tab_storage(context, state)
            yield context
        finally:
            context.close()
    else:
        browser = playwright.chromium.launch(channel=channel, headless=headless)
        try:
            state = {} if login else session_state(root, site)
            context = browser.new_context(
                **({} if login else {"storage_state": {
                    key: value for key, value in state.items() if key != "sessionStorage"}}))
            if not login:
                restore_tab_storage(context, state)
            yield context
        finally:
            browser.close()


def restore_tab_storage(context, state):
    context.add_init_script(
        "(() => { const origins = " + json.dumps(state.get("sessionStorage", {})) + ";"
        "for (const [key, value] of Object.entries(origins[location.origin] || {})) {"
        "if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key, value);"
        "} })();")


def site_for(source):
    return source.account.lower() if source.account else "playauto"


def session_state(root, site, context=None, *, page=None):
    import win32crypt

    path = root / "auth" / f"{site}.dpapi"
    entropy = f"MorningRoutineAutomation:{site}".encode()
    if context is None:
        if not path.is_file():
            raise RoutineError("AUTH_MANUAL_REQUIRED")
        try:
            _, payload = win32crypt.CryptUnprotectData(path.read_bytes(), entropy, None, None, 1)
            return json.loads(payload)
        except Exception:
            raise RoutineError("AUTH_MANUAL_REQUIRED") from None
    state = context.storage_state(indexed_db=True)
    origins = {}
    trusted = {"app.playauto.io"} if site == "playauto" else {"wing.coupang.com", "xauth.coupang.com"}
    for tab in ([page] if page is not None else context.pages):
        if not tab.is_closed() and urlsplit(tab.url).hostname in trusted:
            origin = tab.evaluate("location.origin")
            origins[origin] = tab.evaluate("Object.fromEntries(Object.entries(sessionStorage))")
    state["sessionStorage"] = origins
    payload = json.dumps(state).encode()
    encrypted = win32crypt.CryptProtectData(payload, None, entropy, None, None, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(encrypted)
    temp.replace(path)


def text(page, name):
    return page.get_by_text(name, exact=True)


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def control(page, site_settings, key, label=None):
    selector = site_settings.get(key)
    if selector:
        return page.locator(selector)
    if label:
        return button(page, label)
    raise RoutineError("BROWSER_SELECTOR_REQUIRED")


def wait_authenticated(page, site, settings):
    from playwright.sync_api import TimeoutError

    host = urlsplit(LANDING[site]).hostname
    try:
        if page.get_by_role("heading", name="Access Denied", exact=True).count():
            raise RoutineError("SITE_ACCESS_DENIED")
        location = urlsplit(page.url)
        if location.hostname != host or location.path in {"/login.html", "/sso/login"}:
            raise RoutineError("AUTH_MANUAL_REQUIRED")
        if site == "playauto":
            verify_playauto(page)
        else:
            marker = settings.get("account_title")
            if not marker:
                raise RoutineError("COUPANG_ACCOUNT_MARKER_REQUIRED")
            page.wait_for_function("(title) => document.title === title",
                                   arg=marker, timeout=10000)
        if page.locator("input[type=password]:visible").count():
            raise RoutineError("AUTH_MANUAL_REQUIRED")
    except TimeoutError:
        raise RoutineError("AUTH_OR_ACCOUNT_UNVERIFIED") from None


def verify_playauto(check):
    from playwright.sync_api import TimeoutError

    # Keep the tab-scoped login state while navigating the SPA.
    try:
        response = check.goto(ROUTES["orders"], wait_until="domcontentloaded")
        if response is None:
            check.reload(wait_until="domcontentloaded")
    except TimeoutError:
        raise RoutineError("PLAYAUTO_ORDER_NAVIGATION_TIMEOUT") from None
    if urlsplit(check.url).path == "/login.html":
        raise RoutineError("AUTH_MANUAL_REQUIRED")
    try:
        check.locator('select[ng-model="searchForm.date_type"]:visible').wait_for(
            state="visible", timeout=30000)
    except TimeoutError:
        if check.locator("input[type=password]:visible").count():
            raise RoutineError("AUTH_MANUAL_REQUIRED") from None
        try:
            check.reload(wait_until="domcontentloaded")
            check.locator('select[ng-model="searchForm.date_type"]:visible').wait_for(
                state="visible", timeout=30000)
        except TimeoutError:
            if check.locator("input[type=password]:visible").count():
                raise RoutineError("AUTH_MANUAL_REQUIRED") from None
            raise RoutineError("PLAYAUTO_DATE_FILTER_NOT_VISIBLE") from None
    try:
        button(check, "검색").wait_for(state="visible", timeout=10000)
    except TimeoutError:
        raise RoutineError("PLAYAUTO_SEARCH_NOT_VISIBLE") from None


def enroll_account(page, settings):
    from playwright.sync_api import Error

    try:
        page.wait_for_function(
            "() => document.title.startsWith('Coupang Wing')", timeout=15000)
    except Error:
        raise RoutineError("LOGIN_WING_TITLE_UNVERIFIED") from None
    try:
        # These links are present on the authenticated Wing navigation.
        page.get_by_role("link", name="판매자정보", exact=True).wait_for(
            state="visible", timeout=10000)
    except Error:
        raise RoutineError("LOGIN_WING_NAVIGATION_UNVERIFIED") from None
    return {**settings, "account_title": page.title()}


def login_page(context, initial, site):
    from playwright.sync_api import TimeoutError

    hostname = urlsplit(LANDING[site]).hostname

    def is_business(url):
        parsed = urlsplit(url)
        return parsed.hostname == hostname and parsed.path not in {"/login.html", "/sso/login"}

    candidates = [page for page in context.pages if not page.is_closed() and is_business(page.url)]
    if candidates:
        return candidates[-1]
    try:
        initial.wait_for_url(is_business, timeout=20000)
    except TimeoutError:
        candidates = [page for page in context.pages if not page.is_closed() and is_business(page.url)]
        if not candidates:
            raise RoutineError("LOGIN_BUSINESS_TAB_NOT_FOUND") from None
        return candidates[-1]
    return initial


def choose(page, trigger, value):
    if trigger.evaluate("(el) => el.tagName") == "SELECT":
        trigger.select_option(label=value)
        if trigger.locator("option:checked").inner_text().strip() != value:
            raise RoutineError("FILTER_VERIFY_FAILED")
    else:
        trigger.click()
        text(page, value).click()
        trigger.get_by_text(value, exact=True).or_(trigger.filter(has_text=value)).wait_for(state="visible")


def verify_dates(page, site_settings, start, end):
    fields = [control(page, site_settings, "date_start"), control(page, site_settings, "date_end")]
    actual = [field.input_value().strip().replace(".", "-").replace("/", "-") for field in fields]
    if actual != [start.isoformat(), end.isoformat()]:
        raise RoutineError("FILTER_VERIFY_FAILED")


def click_with_notice_recovery(page, target, error_code):
    from playwright.sync_api import TimeoutError

    assessed = set()
    blocked_title = ""
    for attempt in range(5):
        try:
            target.click(timeout=6000)
            return
        except TimeoutError:
            if attempt == 4:
                break
            notice = page.locator(".beta-benefits-modal:visible").filter(has_text="베타 버전 출시")
            tip = page.locator('[class*="_tooltip_"]:visible').filter(
                has=page.get_by_role("button", name="광고로 노출 늘리기", exact=True))
            modals = page.locator('[role="dialog"]:visible, dialog[open]:visible, '
                                  '[data-wuic-props*="name:modal"]:visible')
            dialogs = modals.filter(
                has_text=re.compile("가이드|둘러보기|새로운 기능|공지사항|이용 안내|사용 방법|업데이트 안내"))
            closed = False
            for dialog, action in (
                (notice, notice.get_by_role("button", name="확인", exact=True)),
                (tip, tip.locator('button[class*="_closeBtn_"]')),
                (dialogs, dialogs.get_by_role("button", name=re.compile(r"^(닫기|건너뛰기|나중에|끄기|그만 보기|×|✕)$"))),
                (dialogs, dialogs.get_by_role("button", name=re.compile(r"^(다음|다음으로|확인|완료)$"))),
            ):
                if dialog.count() != 1 or action.count() != 1 or not action.is_visible():
                    continue
                # Wing's beta notice has an optional "다시 보지 않기" checkbox.
                # Leave it unchecked and dismiss only the identified announcement.
                inputs = ('input:not([type="hidden"]):not([type="checkbox"])'
                          if dialog is notice else 'input:not([type="hidden"])')
                if dialog.locator(f'{inputs}:visible, textarea:visible, select:visible').count():
                    continue
                if dialog is dialogs and SENSITIVE.search(dialog.inner_text()):
                    continue
                try:
                    action.click(timeout=3000)
                except TimeoutError:
                    continue
                closed = True
                break
            if closed:
                continue
            if modals.count() != 1:
                break
            heading = modals.get_by_role("heading").filter(visible=True)
            title = heading.first.inner_text(timeout=1000) if heading.count() else modals.get_attribute("aria-label")
            blocked_title = safe_notice_title(title or "")
            if modals.locator('input:not([type="hidden"]):visible, textarea:visible, select:visible').count():
                break
            if SENSITIVE.search(modals.inner_text()):
                break
            for label in DISMISS_LABELS:
                action = modals.get_by_role("button", name=label, exact=True).filter(visible=True)
                if action.count() != 1 or not action.is_enabled():
                    continue
                fingerprint = (blocked_title, label)
                if fingerprint in assessed:
                    break
                assessed.add(fingerprint)
                if is_dismissible_notice(blocked_title, [label]):
                    try:
                        action.click(timeout=3000)
                        closed = True
                    except TimeoutError:
                        pass
                break
            if not closed:
                break
    if blocked_title:
        raise RoutineError(f"{error_code}|{blocked_title}")
    raise RoutineError(error_code)


def wait_wing_sales_screen(page, source, settings):
    """Retry only pre-download page readiness, never an export submission."""
    from playwright.sync_api import TimeoutError
    heading = page.get_by_role("heading", name=re.compile("판매 분석"))
    for attempt in range(2):
        try:
            heading.wait_for(state="visible", timeout=30000)
            return
        except TimeoutError:
            location = urlsplit(page.url)
            if (location.hostname != urlsplit(WING).hostname or
                    location.path in {"/login.html", "/sso/login"} or
                    page.locator("input[type=password]:visible").count()):
                raise RoutineError("AUTH_MANUAL_REQUIRED") from None
            if page.get_by_role("heading", name="Access Denied", exact=True).count():
                raise RoutineError("SITE_ACCESS_DENIED") from None
            event("판매 분석 화면 준비 지연", 시도=attempt + 1, 제한초=30, **page_state(page))
            if attempt:
                raise RoutineError("WING_SALES_SCREEN_NOT_READY") from None
            event("판매 분석 화면 새로고침 재시도", 다운로드요청="아직 실행하지 않음")
            response = page.reload(wait_until="domcontentloaded", timeout=30000)
            if response is not None and response.status == 403:
                raise RoutineError("SITE_ACCESS_DENIED")
            if response is not None and response.status == 401:
                raise RoutineError("AUTH_MANUAL_REQUIRED")
            wait_authenticated(page, site_for(source), settings)


def prepare(page, source, settings, today):
    from playwright.sync_api import TimeoutError

    url = ROUTES[source.kind]
    if source.kind == "sales":
        url += "?" + urlencode({"start_date": source.query_date, "end_date": source.query_date})
    response = page.goto(url, wait_until="domcontentloaded")
    if response is None and source.kind in {"orders", "fulfillment", "office"}:
        # A hash-only navigation can leave the preceding Angular view mounted.
        response = page.reload(wait_until="domcontentloaded")
    if ((response is not None and response.status == 403)
            or page.get_by_role("heading", name="Access Denied", exact=True).count()):
        raise RoutineError("SITE_ACCESS_DENIED")
    location = urlsplit(page.url)
    if (location.hostname != urlsplit(ROUTES[source.kind]).hostname
            or location.path in {"/login.html", "/sso/login"}
            or (response is not None and response.status == 401)):
        raise RoutineError("AUTH_MANUAL_REQUIRED")

    if source.kind in {"orders", "fulfillment", "office"}:
        inventory = source.kind == "office"
        basis = page.locator(settings.get("date_basis", 'select[ng-model="searchForm.date_type"]:visible'))
        try:
            choose(page, basis, "등록일" if inventory else "결제 완료일")
        except TimeoutError:
            raise RoutineError("PLAYAUTO_DATE_BASIS_NOT_FOUND") from None
        try:
            control(page, settings, "all_dates" if inventory else "yesterday",
                    "전체" if inventory else "어제").click()
        except TimeoutError:
            raise RoutineError("PLAYAUTO_DATE_PRESET_NOT_FOUND") from None
        date_fields = {**settings, "date_start": 'input[ng-model="searchForm.sdate"]:visible',
                       "date_end": 'input[ng-model="searchForm.edate"]:visible'}
        if not inventory and source.query_date != today - timedelta(days=1):
            for key in ("date_start", "date_end"):
                selected_day = source.query_date if key == "date_start" else source.end_date
                control(page, date_fields, key).click()
                picker = page.locator(".daterangepicker:visible .calendar:visible")
                picker.locator(".yearselect").select_option(str(selected_day.year))
                picker.locator(".monthselect").select_option(str(selected_day.month - 1))
                picker.locator("td.available:not(.off)").filter(
                    has_text=re.compile(rf"^{selected_day.day}$")).click()
        verify_dates(page, date_fields, date(2001, 1, 1) if inventory else source.query_date,
                     today if inventory else source.end_date)
        search = control(page, settings, "search", "검색")
        response_path = settings.get("search_response_contains") or (
            "/app/stock/status" if inventory else "/app/order/list")
        try:
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and urlsplit(response.url).hostname == "pa20.api.playauto.io"
                and urlsplit(response.url).path == response_path
            ) as response:
                search.click()
        except TimeoutError:
            raise RoutineError("PLAYAUTO_SEARCH_RESPONSE_TIMEOUT") from None
        if not response.value.ok:
            raise RoutineError("SEARCH_FAILED")
        verify_dates(page, date_fields, date(2001, 1, 1) if inventory else source.query_date,
                     today if inventory else source.end_date)
        click_with_notice_recovery(page, page.get_by_role("button", name=re.compile("엑셀")),
                                   "PLAYAUTO_EXPORT_MENU_UNAVAILABLE")
        text(page, "통합 엑셀 다운").and_(page.locator(":visible")).click()
        heading = re.compile(r"^전체 (?:SKU상품|주문) [\d,]+건을 Excel로 다운로드합니다")
        page.get_by_role("heading", name=heading).wait_for(state="visible")
        if not inventory:
            title = page.get_by_role("heading", name=heading).inner_text()
            count = int(re.search(r"([\d,]+)건", title).group(1).replace(",", ""))
            if count == 0:
                button(page, "취소").and_(page.locator(":visible")).click()
                return None
        template = "재고관리" if inventory else "매출관리"
        row = page.locator('[role="row"][ui-grid-row]').filter(has=text(page, template))
        row.click()
        if not row.evaluate("(el) => el.parentElement.classList.contains('ui-grid-row-selected')"):
            raise RoutineError("EXPORT_TEMPLATE_UNVERIFIED")
        if inventory:
            option = page.get_by_role(
                "checkbox", name="추가 시트로 원산지, 배송처, 매입처 리스트 다운로드")
            if option.is_checked():
                option.uncheck()
            if option.is_checked():
                raise RoutineError("EXPORT_OPTION_VERIFY_FAILED")
        return control(page, settings, "download", "다운로드")

    if source.kind == "inventory":
        page.get_by_role("heading", name="재고현황", exact=True).wait_for(state="visible")
        click_with_notice_recovery(page, page.get_by_role("button", name=re.compile(r"^엑셀 다운로드")),
                                   "WING_INVENTORY_EXPORT_MENU_UNAVAILABLE")
        return text(page, "엑셀 다운로드 요청")

    wait_wing_sales_screen(page, source, settings)
    expected = [source.query_date.isoformat()]
    page.wait_for_url(lambda url: all(parse_qs(urlsplit(url).query).get(key) == expected
                                     for key in ("start_date", "end_date")))
    click_with_notice_recovery(page, text(page, "엑셀 다운로드"), "WING_SALES_EXPORT_MENU_UNAVAILABLE")
    return text(page, "상품별 판매")


def collect_one(page, source, today, settings, run, status, files, save):
    def response_error(response):
        try:
            if response.status >= 400 and response.request.resource_type in {"document", "xhr", "fetch"}:
                event("사이트 HTTP 오류", HTTP상태=response.status, URL=safe_url(response.url))
        except Exception:
            pass

    def request_error(request):
        try:
            if request.resource_type in {"document", "xhr", "fetch"}:
                match = re.search(r"net::[A-Z_]+", request.failure or "")
                event("사이트 통신 실패", 통신오류=match.group() if match else "요청 실패", URL=safe_url(request.url))
        except Exception:
            pass

    with context(작업=source.key, 계정=site_for(source), 실행폴더=str(run), 단계="수집 시작"):
        with operation("원본 수집", 기존상태=status.get(source.key, "신규")):
            try:
                if page is not None:
                    page.on("response", response_error)
                    page.on("requestfailed", request_error)
                return _collect_one(page, source, today, settings, run, status, files, save)
            except Exception as error:
                code = str(error) if isinstance(error, RoutineError) else "PAGE_STRUCTURE_OR_DOWNLOAD_FAILED"
                folder = run / source.folder / source.key.rsplit(":", 1)[-1]
                try:
                    candidates = [{"파일": p.name, "바이트": p.stat().st_size} for p in folder.iterdir() if p.is_file()][:20] if folder.is_dir() else []
                except OSError:
                    candidates = ["파일 목록 읽기 실패"]
                failure(code, error, 저장폴더=str(folder), 파일목록=candidates, **page_state(page))
                raise
            finally:
                if page is not None:
                    try:
                        page.remove_listener("response", response_error)
                        page.remove_listener("requestfailed", request_error)
                    except Exception:
                        pass


def _collect_one(page, source, today, settings, run, status, files, save):
    from playwright.sync_api import TimeoutError

    if source.key in files:
        path = (run / files[source.key]).resolve()
        if not path.is_relative_to(run / source.folder) or not path.is_file():
            raise RoutineError("SOURCE_PATH_INVALID")
        read_export(path, source)
        event("기존 원본 재검증 완료", 파일=str(path), 바이트=path.stat().st_size)
        return
    if status.get(source.key) == "EMPTY":
        return
    folder = run / source.folder / source.key.rsplit(":", 1)[-1]
    if status.get(source.key) == "PREPARING" and folder.is_dir():
        candidates = list(folder.glob("*.xlsx"))
        if len(candidates) == 1 and not list(folder.glob("*.partial")):
            status[source.key] = "DOWNLOADED"
    if status.get(source.key) in {"REQUESTED", "DOWNLOADED", "DOWNLOAD_UNCERTAIN"}:
        candidates = list(folder.glob("*.xlsx"))
        if len(candidates) != 1 or not candidates[0].resolve().is_relative_to(folder):
            raise RoutineError("DOWNLOAD_UNCERTAIN")
        path = candidates[0]
    else:
        set_context(단계="화면 이동·날짜·다운로드 메뉴 준비")
        event("다운로드 화면 준비", **page_state(page))
        trigger = prepare(page, source, settings, today)
        if trigger is None:
            status[source.key] = "EMPTY"
            save()
            event("판매 없음 확인", 결과="정상 종료·파일 불필요")
            return
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            raise RoutineError("DOWNLOAD_DIRECTORY_NOT_EMPTY")
        set_context(단계="다운로드 버튼 확인")
        trigger.wait_for(state="visible")
        event("다운로드 버튼 확인", 활성=trigger.is_enabled(), **page_state(page))
        status[source.key] = "REQUESTED"
        save()
        set_context(단계="다운로드 시작 이벤트 대기")
        event("다운로드 요청", 대기제한초=settings.get("download_timeout_ms", 180000)/1000)
        try:
            with page.expect_download(timeout=settings.get("download_timeout_ms", 180000)) as pending:
                trigger.click()
                event("다운로드 버튼 클릭 완료")
            download = pending.value
            name = download.suggested_filename
            set_context(단계="다운로드 파일 저장")
            event("다운로드 이벤트 수신", 파일=name, URL=safe_url(download.url))
            if (Path(name).name != name or not name.startswith(PREFIXES[source.kind])
                    or Path(name).suffix.lower() != ".xlsx"):
                raise RoutineError("DOWNLOAD_INVALID")
            path = folder / name
            temp = path.with_suffix(".partial")
            download.save_as(temp)
            if not temp.stat().st_size:
                raise RoutineError("DOWNLOAD_INVALID")
            temp.replace(path)
            event("다운로드 저장 완료", 파일=str(path), 바이트=path.stat().st_size)
        except TimeoutError as error:
            event("다운로드 이벤트 대기 시간 초과", 예외종류=type(error).__name__)
            raise RoutineError("DOWNLOAD_UNCERTAIN") from None
        status[source.key] = "DOWNLOADED"
        save()

    set_context(단계="엑셀 구조·내용 검증")
    result = read_export(path, source)
    event("엑셀 검증 완료", 파일=str(path), 행수=len(result.rows), 바이트=path.stat().st_size)
    files[source.key] = path.relative_to(run).as_posix()
    status[source.key] = "VALIDATED"
    save()


def retryable_download(run, source, error):
    if str(error) != "DOWNLOAD_UNCERTAIN":
        return False
    folder = run / source.folder / source.key.rsplit(":", 1)[-1]
    return folder.is_dir() and not any(folder.iterdir())


def main(argv=None, state=None):
    parser = argparse.ArgumentParser(description="오전 루틴 브라우저 수집")
    parser.add_argument("command", choices=["login", "collect"])
    parser.add_argument("--site", choices=LANDING)
    parser.add_argument("--config", type=Path, default=default_config())
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--channel", choices=["chromium", "chrome", "msedge"])
    parser.add_argument("--persistent", action="store_true")
    parser.add_argument("--playauto-login", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "login" and not args.site:
        parser.error("login requires --site")
    if args.command == "collect" and not args.run_dir:
        parser.error("collect requires --run-dir")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("BROWSER_SETUP_OR_CONFIG_INVALID", file=sys.stderr)
        return 2
    from playwright.sync_api import Error

    try:
        root = user_root()
        cfg = yaml.safe_load(args.config.read_text(encoding="utf-8-sig"))
        config = cfg.get("browser", {})
        with (nullcontext(state) if state is not None else RunState(root)), sync_playwright() as playwright:
            channel = args.channel or config.get("channel", "chromium")
            if channel not in {"chromium", "chrome", "msedge"}:
                raise RoutineError("BROWSER_CHANNEL_INVALID")
            if args.command == "login":
                site = args.site
                site_settings = config.get(site, {})
                persistent = True
                channel = args.channel or site_settings.get("channel", channel)
                with site_context(playwright, root, site, channel, False, persistent, login=True) as ctx:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(LANDING[site], wait_until="domcontentloaded")
                    from .auto_login import ensure_authenticated
                    from .runtime import login_credentials_path
                    ready = False
                    if login_credentials_path(site).exists() and (
                            site == "playauto" or site_settings.get("account_title")):
                        try:
                            page = ensure_authenticated(page, site, site_settings, root, manual=True)
                            ready = True
                        except RoutineError as error:
                            print(site, str(error), flush=True)
                    if not ready:
                        input("브라우저에서 지정한 계정으로 로그인한 뒤 여기에 Enter를 누르세요. ")
                    page = login_page(ctx, page, site)
                    if site != "playauto" and not site_settings.get("account_title"):
                        site_settings = enroll_account(page, site_settings)
                    wait_authenticated(page, site, site_settings)
                    session_state(root, site, ctx, page=page)
                    (root / "auth" / f"{site}-login-attempt.json").unlink(missing_ok=True)
                    cfg.setdefault("browser", {}).setdefault(site, {}).update(
                        site_settings, channel=channel, persistent_profile=persistent)
                    args.config.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False),
                                           encoding="utf-8")
                print(site, "SESSION_SAVED")
                return 0

            run = args.run_dir.resolve()
            run.mkdir(parents=True, exist_ok=True)
            index = run / "collection.json"
            if not index.exists() and any(run.iterdir()):
                raise RoutineError("COLLECTION_RUN_DIRECTORY_NOT_EMPTY")
            data = json.loads(index.read_text(encoding="utf-8")) if index.exists() else {
                "run_date": datetime.now(SEOUL).date().isoformat(), "files": {}, "status": {},
                "playauto_range": True,
            }
            today = date.fromisoformat(data["run_date"])
            data["playauto_range"] = True
            status, files = data["status"], data["files"]
            errors = data.setdefault("errors", {})

            def save():
                atomic_json(index, data)
                atomic_json(run / "inputs.json", {"run_date": data["run_date"], "files": files,
                            "playauto_range": data.get("playauto_range", False),
                            "empty_sources": [key for key, value in status.items() if value == "EMPTY"]})

            sources = expected_sources(today, load_calendar(cfg, args.config.resolve().parent),
                                       legacy_playauto=not data.get("playauto_range", False))
            save()
            failed = False
            for site, landing in LANDING.items():
                tasks = [source for source in sources if site_for(source) == site]
                for source in tasks:
                    if source.key in files:
                        collect_one(None, source, today, {}, run, status, files, save)
                        errors.pop(source.key, None)
                save()
                tasks = [source for source in tasks if source.key not in files
                         and status.get(source.key) != "EMPTY"
                         and (not args.site or args.site == site)]
                pending_tasks = [source for source in tasks if status.get(source.key) in
                                 {"REQUESTED", "DOWNLOADED", "DOWNLOAD_UNCERTAIN"}]
                for source in pending_tasks:
                    try:
                        collect_one(None, source, today, {}, run, status, files, save)
                        errors.pop(source.key, None)
                        save()
                        print(source.key, status[source.key])
                    except RoutineError as error:
                        if retryable_download(run, source, error):
                            status.pop(source.key, None)
                        else:
                            failed = True
                        errors[source.key] = str(error)
                        save()
                        print(source.key, error)
                tasks = [source for source in tasks if source.key not in files and
                         (source not in pending_tasks or source.key not in status)]
                if any(source.key not in files and source.key in status for source in pending_tasks):
                    continue
                if not tasks:
                    continue
                context_scope = ExitStack()
                page = None
                try:
                    site_settings = config.get(site, {})
                    from .auto_login import ensure_authenticated
                    from .runtime import login_credentials_path
                    site_channel = args.channel or site_settings.get("channel", channel)
                    interactive = site == "playauto" and args.playauto_login
                    missing_session = False
                    if interactive:
                        try:
                            session_state(root, site)
                        except RoutineError:
                            missing_session = True
                    if (not (root / "auth" / f"{site}.dpapi").exists()
                            and login_credentials_path(site).exists()):
                        missing_session = True
                    # Reuse the same browser profile and launch mode as manual login.
                    def open_context(*, headed, login, background=False):
                        return context_scope.enter_context(site_context(
                            playwright, root, site, site_channel, headless=not headed,
                            persistent=True, login=login, background=background))

                    ctx = open_context(headed=args.headed or missing_session, login=missing_session)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(landing, wait_until="domcontentloaded")
                    try:
                        page = ensure_authenticated(page, site, site_settings, root)
                    except RoutineError as error:
                        if (site == "playauto" and not args.headed and
                                str(error) == "PLAYAUTO_DATE_FILTER_NOT_VISIBLE"):
                            context_scope.close()
                            ctx = open_context(headed=True, login=False, background=True)
                            page = ctx.pages[0] if ctx.pages else ctx.new_page()
                            page.goto(landing, wait_until="domcontentloaded")
                            try:
                                page = ensure_authenticated(page, site, site_settings, root)
                            except RoutineError as retry_error:
                                error = retry_error
                            else:
                                error = None
                        if error is None:
                            pass
                        elif not interactive or str(error) != "AUTH_MANUAL_REQUIRED":
                            raise error
                        else:
                            context_scope.close()
                            ctx = open_context(headed=True, login=True)
                            page = ctx.pages[0] if ctx.pages else ctx.new_page()
                            page.goto(landing, wait_until="domcontentloaded")
                            print("PLAYAUTO_LOGIN_REQUIRED", flush=True)
                            if not sys.stdin.readline():
                                raise error
                            page = login_page(ctx, page, site)
                            wait_authenticated(page, site, site_settings)
                    session_state(root, site, ctx, page=page)
                    if interactive:
                        print("PLAYAUTO_SESSION_VERIFIED", flush=True)
                    for source in tasks:
                        if today != datetime.now(SEOUL).date():
                            raise RoutineError("COLLECTION_DATE_EXPIRED")
                        settings = {**config.get(site, {}), **config.get(site, {}).get(source.kind, {})}
                        try:
                            status[source.key] = "PREPARING"
                            errors.pop(source.key, None)
                            save()
                            # Keep tab-scoped authentication through all downloads.
                            collect_one(page, source, today, settings, run, status, files, save)
                            errors.pop(source.key, None)
                            save()
                            session_state(root, site, ctx, page=page)
                            print(source.key, status[source.key])
                        except (Error, RoutineError) as error:
                            failed = True
                            if isinstance(error, RoutineError):
                                errors[source.key] = str(error)
                                print(source.key, error)
                            else:
                                errors[source.key] = "PAGE_STRUCTURE_OR_DOWNLOAD_FAILED"
                                frames = traceback.extract_tb(error.__traceback__)
                                line = next(frame.lineno for frame in reversed(frames)
                                            if Path(frame.filename).name == "browser.py")
                                print(source.key, "PAGE_STRUCTURE_OR_DOWNLOAD_FAILED", f"browser.py:{line}")
                            save()
                            if errors[source.key] in {"AUTH_MANUAL_REQUIRED", "SITE_ACCESS_DENIED"}:
                                raise
                            if site != "playauto" and status.get(source.key) in {"REQUESTED", "DOWNLOAD_UNCERTAIN"}:
                                break
                except (Error, RoutineError) as error:
                    failed = True
                    failure(str(error) if isinstance(error, RoutineError) else "BROWSER_OPERATION_FAILED", error, 계정=site, 단계="계정 접속·수집", **page_state(page))
                    code = str(error) if isinstance(error, RoutineError) else "BROWSER_OPERATION_FAILED"
                    for source in tasks:
                        if source.key not in files:
                            errors[source.key] = code
                    save()
                    print(site, code)
                finally:
                    context_scope.close()
            selected = [source for source in sources if not args.site or site_for(source) == args.site]
            return 1 if failed or any(source.key not in files and status.get(source.key) != "EMPTY"
                                     for source in selected) else 0
    except RoutineError as error:
        failure(str(error), error, 단계="브라우저 실행")
        print(error, file=sys.stderr)
        return 2
    except (ImportError, OSError, KeyError, ValueError, yaml.YAMLError) as error:
        failure("BROWSER_SETUP_OR_CONFIG_INVALID", error, 단계="브라우저 설정·시작")
        frames = traceback.extract_tb(error.__traceback__)
        local = [frame for frame in frames if Path(frame.filename).name in {"browser.py", "core.py"}]
        origin = local[-1]
        print("BROWSER_SETUP_OR_CONFIG_INVALID", type(error).__name__,
              f"{Path(origin.filename).name}:{origin.lineno}",
              f"winerror={getattr(error, 'winerror', None)}", file=sys.stderr)
        return 2
    except Error as error:
        failure("BROWSER_OPERATION_FAILED", error, 단계="브라우저 실행")
        frames = traceback.extract_tb(error.__traceback__)
        local = [frame for frame in frames if Path(frame.filename).name == "browser.py"]
        print("BROWSER_OPERATION_FAILED", type(error).__name__,
              f"browser.py:{local[-1].lineno}" if local else "", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
