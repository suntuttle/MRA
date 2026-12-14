"""Submit saved account credentials once when the expected login form is present."""
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit

from .core import RoutineError, atomic_json
from .runtime import read_login_credentials
from .diagnostics import event, failure, page_state


def auto_login(page, site, settings, root, *, manual=False):
    from playwright.sync_api import Error
    from .browser import LANDING, login_page, session_state, wait_authenticated

    try:
        credentials = read_login_credentials(site)
    except Exception:
        raise RoutineError("LOGIN_CREDENTIALS_UNREADABLE") from None
    if not credentials:
        raise RoutineError("AUTH_MANUAL_REQUIRED")
    domain = "playauto.io" if site == "playauto" else "coupang.com"
    url = urlsplit(page.url)
    if url.scheme != "https" or not (url.hostname == domain or (url.hostname or "").endswith("." + domain)):
        raise RoutineError("LOGIN_FORM_UNVERIFIED")
    password = page.locator('input[type="password"]:visible')
    username = page.locator(
        'input[autocomplete="username"]:visible, input[type="email"]:visible, '
        'input[name="username"]:visible, input[name="userId"]:visible, '
        'input[name="loginId"]:visible, input[id="login-email-input"]:visible, '
        'input[id="username"]:visible')
    submit = page.get_by_role("button", name=re.compile(r"^(로그인|로그인하기|Log in|Sign in)$", re.I))
    if submit.count() != 1 and site in {"bomnal", "mitchu"}:
        submit = page.locator('input#kc-login[type="submit"]:visible')
    if password.count() != 1 or username.count() != 1 or submit.count() != 1:
        raise RoutineError("LOGIN_FORM_UNVERIFIED")
    stamp = root / "auth" / f"{site}-login-attempt.json"
    now = datetime.now(timezone.utc).timestamp()
    if stamp.exists() and not manual:
        try:
            previous = json.loads(stamp.read_text(encoding="utf-8"))
            if now - previous["attempted_at"] < 1800:
                raise RoutineError("AUTO_LOGIN_COOLDOWN")
        except (OSError, ValueError, KeyError, TypeError):
            raise RoutineError("AUTO_LOGIN_COOLDOWN") from None
    stamp.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(stamp, {"attempted_at": now})
    try:
        username.fill(credentials["username"])
        password.fill(credentials["password"])
        password.press("Tab")
        print(site, "AUTO_LOGIN_SUBMIT", flush=True)
        submit.click(timeout=10000)
        page.wait_for_function(
            "() => ![...document.querySelectorAll('input[type=password]')].some(e => e.getClientRects().length)",
            timeout=20000)
        page = login_page(page.context, page, site)
        page.goto(LANDING[site], wait_until="domcontentloaded", timeout=20000)
        wait_authenticated(page, site, settings)
        session_state(root, site, page.context, page=page)
    except (Error, RoutineError) as error:
        failure("AUTO_LOGIN_REQUIRES_ATTENTION", error, 계정=site, 단계="로그인 제출 후 완료 확인", **page_state(page))
        print(site, "AUTO_LOGIN_NOT_COMPLETED", flush=True)
        raise RoutineError("AUTO_LOGIN_REQUIRES_ATTENTION") from None
    finally:
        credentials.clear()
    stamp.unlink(missing_ok=True)
    print(site, "AUTO_LOGIN_SUCCESS", flush=True)
    return page


def ensure_authenticated(page, site, settings, root, *, manual=False):
    from .browser import wait_authenticated

    try:
        wait_authenticated(page, site, settings)
        return page
    except RoutineError as error:
        if str(error) not in {"AUTH_MANUAL_REQUIRED", "AUTH_OR_ACCOUNT_UNVERIFIED"}:
            raise
    return auto_login(page, site, settings, root, manual=manual)
