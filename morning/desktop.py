from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

import yaml
from PySide6.QtCore import QObject, Signal, QPointF, QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QTextEdit, QVBoxLayout, QWidget,
)

from .runtime import (
    VERSION, ensure_config, gemini_key_path, import_google_credentials, read_gemini_key,
    resources, save_gemini_key, save_settings, user_root,
    login_credentials_path, read_login_credentials, save_login_credentials,
)
from .__main__ import load_calendar
from .core import expected_sources
from .runner import SEOUL


TASK_NAMES = {
    "revenue": "전일 매출관리",
    "revenue-file-orders": "매출관리 · 전체 매출 파일",
    "revenue-file-fulfillment": "매출관리 · 물류배송 파일",
    "revenue-file-bomnal": "매출관리 · 봄날 로켓그로스 집계",
    "revenue-file-mitchu": "매출관리 · 믿추 로켓그로스 집계",
    "revenue-orders": "매출관리 · 전체 매출 반영",
    "revenue-fulfillment": "매출관리 · 도착보장 반영",
    "revenue-daily": "매출관리 · 일매출 AB:AC:AD",
    "revenue-delivery-formula": "매출관리 · 도착보장 수식 확인",
    "revenue-trial": "체험단 매출",
    "orders": "플레이오토 전체 주문", "fulfillment": "플레이오토 물류배송",
    "office": "플레이오토 사무실 재고", "inventory": "재고 파일",
    "sales": "상품별 판매", "inventory-replace": "쿠팡 통합 재고",
    "inventory-updated": "재고 반영 시각", "sales-updated": "판매 반영 시각",
    "timestamp": "메인 완료 시각",
}
ACCOUNT_NAMES = {"BOMNAL": "쿠팡 봄날", "MITCHU": "쿠팡 믿추"}
STATUS_LABELS = {
    "SUCCESS": ("시트 반영 완료", "#17613c"),
    "SKIPPED_DUPLICATE": ("기반영 확인", "#17613c"),
    "PLANNED": ("반영 예정", "#244e85"),
    "VALIDATED": ("파일 검증 완료", "#244e85"),
    "COLLECTED_FOR_V2": ("파일 저장 완료", "#244e85"),
    "FAILED": ("확인 필요", "#a12924"),
    "NEEDS_CONFIRMATION": ("승인 필요", "#a12924"),
    "BLOCKED": ("반영 보류", "#8a4900"),
    "WAITING": ("대기 중", "#53636b"),
    "PREPARING": ("수집 중", "#5945c2"),
    "PROCESSING": ("검증·반영 중", "#5945c2"),
    "REQUESTED": ("다운로드 중", "#5945c2"),
    "INTERRUPTED": ("실행 중단", "#a12924"),
    "EMPTY": ("판매 없음 · 완료", "#17613c"),
    "RULES_PENDING": ("집계 기준 미확정", "#8a4900"),
    "DOWNLOADED": ("다운로드 완료", "#244e85"),
}
ERROR_HELP = {
    "REVENUE_DESTINATION_REQUIRED": "설정에서 대상 연도의 매출관리 스프레드시트 링크를 등록해 주세요.",
    "REVENUE_DOCUMENT_YEAR_UNVERIFIED": "집계 연도에 해당하는 매출관리 문서를 설정에 등록해 주세요.",
    "REVENUE_SOURCE_MISSING": "해당 날짜의 정상 수집 파일 또는 0건 기록을 찾지 못했습니다.",
    "REVENUE_EXISTING_CONFLICT": "기존 매출 데이터와 새 파일이 다릅니다. 중복 입력을 보류했습니다.",
    "REVENUE_TARGET_HEADERS_UNVERIFIED": "월별 플토 시트의 B:Q 헤더와 원본 파일 구조를 확인해 주세요.",
    "REVENUE_DATE_ROW_UNVERIFIED": "일매출 시트 A열에서 해당 날짜를 하나로 특정하지 못했습니다.",
    "REVENUE_DELIVERY_FORMULA_UNVERIFIED": "일매출 P열의 도착보장 집계 수식을 확인해야 합니다.",
    "REVENUE_TRIAL_RULES_PENDING": "체험단의 기준 날짜와 금액 열을 정하면 집계를 연결할 수 있습니다.",
    "REVENUE_ORDER_SCHEMA": "전체 매출·물류배송의 A:P 열 구조를 확인해 주세요.",
    "REVENUE_FULFILLMENT_ACCOUNT": "물류배송의 쇼핑몰 값이 스마트스토어인지 확인해 주세요.",
    "REVENUE_SALES_SCHEMA": "쿠팡 파일의 옵션 ID·판매방식·매출·판매량 열을 확인해 주세요.",
    "REVENUE_TARGET_CHANGED_PENDING": "이전 위치에 반영 확인 중인 작업이 있습니다. 기존 반영 여부를 확인한 뒤 재개해야 합니다.",
    "REVENUE_SALES_CHANNEL": "쿠팡 파일의 판매방식 구분을 확인해 주세요.",
    "AUTO_LOGIN_REQUIRES_ATTENTION": "자동 로그인 후 인증을 완료하지 못했습니다. 해당 계정의 로그인 버튼으로 추가 인증 또는 계정 정보를 확인하세요.",
    "AUTO_LOGIN_COOLDOWN": "최근 자동 로그인 시도가 있어 재시도를 잠시 보류했습니다. 저장한 계정 정보를 확인하거나 직접 로그인하세요.",
    "LOGIN_FORM_UNVERIFIED": "로그인 입력란을 확인하지 못했습니다. 해당 계정의 로그인 버튼으로 화면을 확인하세요.",
    "LOGIN_CREDENTIALS_UNREADABLE": "저장한 로그인 정보를 읽지 못했습니다. 설정에서 다시 등록하세요.",
    "PLAYAUTO_DATE_FILTER_NOT_VISIBLE": "플레이오토 주문 화면의 날짜 필터를 확인하지 못했습니다. 브라우저 보기를 켜고 주문 화면의 안내 창과 검색 조건을 확인하세요.",
    "AUTH_MANUAL_REQUIRED": "로그인이 필요합니다. 해당 계정의 로그인 버튼을 이용하세요.",
    "DOWNLOAD_UNCERTAIN": "다운로드 완료 여부를 확인하지 못했습니다. 실행 폴더에서 파일을 확인하세요.",
    "EXISTING_DATE_REVIEW_REQUIRED": "시트에 같은 계정·날짜가 있습니다. 기존 행과 수집 결과를 비교하세요.",
    "MANUAL_REVIEW_REQUIRED": "이전 실행 결과와 차이가 있습니다. 시트와 로그를 비교하세요.",
    "TIMESTAMP_MERGE_MISMATCH": "메인 시트의 완료 시각 칸을 확인하지 못했습니다. AD2:AG4 또는 AD3:AG4 병합 영역과 상세 로그를 확인하세요.",
    "INCOMPLETE_INVENTORY": "봄날과 믿추 재고 파일이 모두 검증되면 반영할 수 있습니다.",
    "SITE_ACCESS_DENIED": "사이트에서 접속을 거부했습니다. 브라우저에서 접속 상태를 확인하세요.",
    "SOURCE_MISSING": "수집 파일을 찾을 수 없습니다. 실행 폴더를 확인하세요.",
    "PAGE_STRUCTURE_OR_DOWNLOAD_FAILED": "사이트 화면 또는 다운로드에 문제가 있습니다. 로그를 확인하세요.",
    "PLAYAUTO_DATE_BASIS_NOT_FOUND": "날짜 기준 선택란을 찾지 못했습니다. 브라우저 보기를 켜고 화면을 확인하세요.",
    "PLAYAUTO_DATE_PRESET_NOT_FOUND": "조회 기간 버튼을 찾지 못했습니다. 브라우저 보기를 켜고 화면을 확인하세요.",
    "PLAYAUTO_SEARCH_RESPONSE_TIMEOUT": "플레이오토 검색 결과를 확인하지 못했습니다. 브라우저 보기를 켜고 조회 화면을 확인하세요.",
    "WING_SALES_SCREEN_NOT_READY": "쿠팡 판매 분석 화면이 준비되지 않았습니다. 새로고침 재시도도 실패했습니다. 브라우저 보기에서 접속 상태를 확인하세요.",
    "WING_SALES_EXPORT_MENU_UNAVAILABLE": "Wing 판매 분석의 엑셀 다운로드 메뉴를 열지 못했습니다. 브라우저 보기에서 화면을 확인하세요.",
    "WING_INVENTORY_EXPORT_MENU_UNAVAILABLE": "Wing 재고의 엑셀 메뉴를 열지 못했습니다. 브라우저 보기에서 안내 창을 확인하세요.",
    "PLAYAUTO_EXPORT_MENU_UNAVAILABLE": "플레이오토 엑셀 메뉴를 열지 못했습니다. 브라우저 보기에서 안내 창을 확인하세요.",
}


def task_display(key, details, dry_run):
    kind, *parts = key.split(":")
    title = TASK_NAMES.get(kind, kind)
    if len(parts) == 2:
        title = f"{ACCOUNT_NAMES.get(parts[0], parts[0])} {title}"
    state = details.get("status", "WAITING")
    label, color = STATUS_LABELS.get(state, ("상태 확인", "#53636b"))
    error = details.get("error_code")
    code, _, notice = (error or "").partition("|")
    note = ERROR_HELP.get(code, "상세 로그를 확인하세요." if code else "")
    if notice:
        note = f"‘{notice}’ 창을 확인한 뒤 실패 지점부터 계속을 누르세요."
    if "sales" in details and "quantity" in details:
        note = f"매출 {details['sales']:,}원 · 판매량 {details['quantity']:,}개"
    if details.get("changed_accounts") is not None:
        note = (note + f" · 도착보장 변경 {details['changed_accounts']}행").strip(" ·")
    evidence = details.get("evidence", {})
    if "combined_sales" in evidence:
        quantity = evidence["BOMNAL"]["quantity"] + evidence["MITCHU"]["quantity"]
        note = f"로켓그로스 합계 {evidence['combined_sales']:,}원 · {quantity:,}개"
    target = details.get("written_range")
    count = details.get("row_count")
    if error and state == "BLOCKED":
        label, color = STATUS_LABELS["FAILED"]
    elif state == "BLOCKED":
        note = "앞선 작업에 확인할 항목이 있습니다."
    elif state == "COLLECTED_FOR_V2":
        note = "엑셀 저장이 끝났습니다."
    elif state == "EMPTY":
        note = "조회 결과 0건을 확인하고 다운로드 창을 닫았습니다."
    elif details.get("grouped_dates"):
        label = "기간 반영 완료" if state == "SUCCESS" else "기간 반영 예정"
        note = f"{count or 0:,}행 · 날짜별 반영 결과 확인 완료"
    elif state in {"PLANNED", "SUCCESS", "SKIPPED_DUPLICATE"}:
        if target:
            note = ("예정 범위 " if state == "PLANNED" else "시트 범위 ") + target
        elif count == 0:
            label, color = "반영할 행 없음", "#53636b"
    if dry_run and state == "SKIPPED_DUPLICATE":
        note = "이전 반영 확인" + (f" · {target}" if target else "")
    if count is not None and count > 0 and not error:
        note = f"{count:,}행" + (f" · {note}" if note else "")
    return (title, parts[-1] if parts else "", label, note), color


def configure_fonts(app):
    font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "malgun.ttf"
    if font.is_file():
        QFontDatabase.addApplicationFont(str(font))
    app.setFont(QFont("Malgun Gothic", 10))


def child_command(arguments):
    if getattr(sys, "frozen", False):
        from .update_integration import installation
        return sys.executable, (["--worker", *arguments] if installation() else arguments)
    return sys.executable, ["-u", str(Path(__file__).resolve().parent.parent / "launcher.py"), *arguments]


class RouteLight(QWidget):
    def __init__(self, color, symbol, first, last):
        super().__init__()
        self.color = QColor(color)
        self.symbol = symbol
        self.first = first
        self.last = last
        self.setFixedWidth(44)
        self.setMinimumHeight(42)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(22, 24)
        painter.setPen(QPen(QColor("#d9d4e9"), 2))
        painter.drawLine(QPointF(22, 24 if self.first else 0),
                         QPointF(22, 24 if self.last else self.height()))
        painter.setPen(Qt.PenStyle.NoPen)
        halo = QColor(self.color)
        halo.setAlpha(42 if self.symbol else 22)
        painter.setBrush(halo)
        painter.drawEllipse(center, 16, 16)
        painter.setBrush(self.color)
        painter.drawEllipse(center, 11, 11)
        painter.setPen(QColor("white"))
        if self.symbol == "✓":
            painter.setPen(QPen(QColor("white"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(17, 24), QPointF(21, 28))
            painter.drawLine(QPointF(21, 28), QPointF(28, 20))
        else:
            painter.drawText(11, 13, 22, 22, Qt.AlignmentFlag.AlignCenter, self.symbol)


class TaskRoute(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("taskRoute")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("routeBody")
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(8, 8, 12, 8)
        self.rows.setSpacing(0)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.body)
        self.rendered = None
        self.show_tasks({}, False)

    def show_tasks(self, tasks, dry_run):
        if self.rendered == (tasks, dry_run):
            return
        self.rendered = (tasks, dry_run)
        scroll = self.verticalScrollBar().value()
        while self.rows.count():
            widget = self.rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        if not tasks:
            empty = QLabel("실행하면 단계별 진행 상황이 여기에 표시됩니다.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(84)
            self.rows.addWidget(empty)
        for index, (key, details) in enumerate(tasks.items()):
            (title, day, label, note), color = task_display(key, details, dry_run)
            state = details.get("status", "WAITING")
            if state in {"FAILED", "INTERRUPTED"} or (state == "BLOCKED" and details.get("error_code")):
                symbol = "!"
            elif state in {"SUCCESS", "SKIPPED_DUPLICATE", "COLLECTED_FOR_V2", "VALIDATED", "DOWNLOADED", "EMPTY"}:
                color, symbol = "#218657", "✓"
            elif state in {"PREPARING", "PROCESSING", "REQUESTED"}:
                symbol = "▶"
            elif state in {"BLOCKED", "NEEDS_CONFIRMATION", "PLANNED"}:
                symbol = "–"
            else:
                color, symbol = "#8b869e", ""
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(0)
            line.addWidget(RouteLight(color, symbol, index == 0, index == len(tasks) - 1))
            card = QWidget()
            card.setObjectName("routeCard")
            body = QVBoxLayout(card)
            body.setContentsMargins(12, 6, 12, 6)
            body.setSpacing(2)
            header = QHBoxLayout()
            header.setSpacing(12)
            name = QLabel(title)
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setObjectName("routeName")
            header.addWidget(name)
            header.addStretch()
            date_label = QLabel(day)
            date_label.setObjectName("muted")
            header.addWidget(date_label)
            status = QLabel(label)
            status.setStyleSheet(f"color: {color}; font-weight: 700;")
            header.addWidget(status)
            body.addLayout(header)
            if note:
                explanation = QLabel(note)
                explanation.setTextFormat(Qt.TextFormat.PlainText)
                explanation.setWordWrap(True)
                explanation.setObjectName("muted")
                body.addWidget(explanation)
            card.setToolTip(details.get("error_code", ""))
            line.addWidget(card, 1)
            self.rows.addWidget(row)
        self.verticalScrollBar().setValue(scroll)


class SettingsDialog(QDialog):
    def __init__(self, parent, path):
        super().__init__(parent)
        self.setWindowTitle("오전 루틴 설정")
        self.resize(650, 280)
        self.path = path
        self.settings = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        self.credential = self.settings.get("google", {}).get("credentials_path", "")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.spreadsheet = QLineEdit(self.settings.get("google", {}).get("spreadsheet_id", ""))
        form.addRow("Google Sheets 링크 또는 ID", self.spreadsheet)
        self.credential_label = QLabel("인증 파일 등록됨" if self.credential else "Google 인증 파일을 등록해 주세요")
        choose = QPushButton("Google JSON 인증 파일 등록")
        choose.clicked.connect(self.import_key)
        form.addRow(self.credential_label, choose)
        self.unattended = QCheckBox("예약 실행 시 재고 범위의 백업 및 교체 허용")
        self.unattended.setChecked(
            self.settings.get("automation", {}).get("allow_unattended_inventory_clear") is True)
        form.addRow(self.unattended)
        self.gemini_status = QLabel()
        ai_controls = QHBoxLayout()
        add_key = QPushButton("Gemini 키 등록 / 변경")
        add_key.clicked.connect(self.register_gemini_key)
        ai_controls.addWidget(add_key)
        self.remove_gemini = QPushButton("키 삭제")
        self.remove_gemini.clicked.connect(self.remove_gemini_key)
        ai_controls.addWidget(self.remove_gemini)
        form.addRow("AI 팝업 판별", self.gemini_status)
        form.addRow("", ai_controls)
        transfer_password = QPushButton("새 PC 이전용 암호 보기")
        transfer_password.clicked.connect(self.show_transfer_password)
        form.addRow("단일 EXE 계정 이전", transfer_password)
        self.refresh_gemini_status()
        revenue = self.settings.get("revenue", {})
        self.revenue_enabled = QCheckBox("오전 루틴 후 전일 매출관리 자동 실행")
        self.revenue_enabled.setChecked(revenue.get("enabled", True))
        form.addRow(self.revenue_enabled)
        self.revenue_year = QLineEdit(str((datetime.now(SEOUL).date() - timedelta(days=1)).year))
        self.revenue_document = QLineEdit()
        documents = revenue.get("spreadsheets", {})
        self.revenue_document.setText(documents.get(self.revenue_year.text(),
            self.settings.get("google", {}).get("future_sales_management_spreadsheet_id", "")))
        self.revenue_year.textChanged.connect(lambda year: self.revenue_document.setText(documents.get(year, "")))
        form.addRow("매출관리 대상 연도", self.revenue_year)
        form.addRow("매출관리 시트 링크 / ID", self.revenue_document)
        self.account_status = {}
        for site, title in (("playauto", "플레이오토"), ("bomnal", "쿠팡 봄날"), ("mitchu", "쿠팡 믿추")):
            controls = QHBoxLayout()
            status = QLabel("등록됨" if login_credentials_path(site).exists() else "미등록")
            self.account_status[site] = status
            controls.addWidget(status)
            register = QPushButton("ID / 비밀번호 등록")
            register.clicked.connect(lambda checked=False, account=site: self.register_account(account))
            controls.addWidget(register)
            remove = QPushButton("삭제")
            remove.clicked.connect(lambda checked=False, account=site: self.remove_account(account))
            controls.addWidget(remove)
            form.addRow(title + " 자동 로그인", controls)
        layout.addLayout(form)
        layout.addWidget(QLabel("다른 PC에서는 Google 인증 파일과 각 계정의 첫 로그인을 다시 등록합니다."))
        buttons = QHBoxLayout()
        save = QPushButton("저장")
        save.clicked.connect(self.save)
        cancel = QPushButton("닫기")
        cancel.clicked.connect(self.reject)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def refresh_gemini_status(self):
        self.remove_gemini.setEnabled(gemini_key_path().exists())
        try:
            registered = bool(read_gemini_key())
            self.gemini_status.setText("키 등록됨" if registered else "꺼짐 · 키 미등록")
        except Exception:
            self.gemini_status.setText("키를 읽을 수 없습니다 · 다시 등록해 주세요")

    def remove_account(self, site):
        try:
            save_login_credentials(site, "", "")
            self.account_status[site].setText("미등록")
        except Exception:
            QMessageBox.warning(self, "삭제 실패", "저장한 계정 정보를 삭제하지 못했습니다.")

    def show_transfer_password(self):
        from .portable import read_transfer_password
        try:
            password = read_transfer_password()
        except Exception:
            password = ""
        if not password:
            QMessageBox.information(self, "이전용 암호", "이전용 EXE를 제작한 기존 PC에서 암호를 확인해 주세요.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("새 PC 이전용 암호")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("새 PC에서 EXE를 처음 실행할 때 입력합니다."))
        value = QLineEdit(password)
        value.setReadOnly(True)
        value.setMinimumWidth(400)
        layout.addWidget(value)
        copy = QPushButton("암호 복사")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(password))
        layout.addWidget(copy)
        close = QPushButton("닫기")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def register_account(self, site):
        dialog = QDialog(self)
        dialog.setWindowTitle("자동 로그인 계정 등록")
        dialog.resize(440, 200)
        layout = QFormLayout(dialog)
        username = QLineEdit()
        try:
            saved = read_login_credentials(site)
            if saved:
                username.setText(saved["username"])
                saved.clear()
        except Exception:
            pass
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow("ID", username)
        layout.addRow("비밀번호", password)
        explanation = QLabel("현재 Windows 계정에 암호화해 즉시 저장합니다. 추가 인증이 필요한 경우 화면에 표시합니다.")
        explanation.setWordWrap(True)
        layout.addRow(explanation)
        buttons = QHBoxLayout()
        cancel = QPushButton("취소")
        cancel.clicked.connect(dialog.reject)
        save = QPushButton("저장")

        def store_account():
            if not username.text().strip() or not password.text():
                QMessageBox.warning(dialog, "입력 확인", "ID와 비밀번호를 모두 입력해 주세요.")
                return
            try:
                save_login_credentials(site, username.text(), password.text())
                (user_root() / "auth" / f"{site}-login-attempt.json").unlink(missing_ok=True)
            except Exception:
                QMessageBox.warning(dialog, "저장 실패", "계정 정보를 저장하지 못했습니다.")
                return
            self.account_status[site].setText("등록됨")
            password.clear()
            dialog.accept()

        save.clicked.connect(store_account)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addRow(buttons)
        dialog.exec()
        password.clear()

    def register_gemini_key(self):
        key, accepted = QInputDialog.getText(
            self, "Gemini API 키",
            "Google AI Studio 발급 키를 붙여넣으세요. 팝업 판별 시 창 제목과 닫기 버튼 문구가 Google로 전송됩니다.",
            QLineEdit.EchoMode.Password)
        if not accepted:
            return
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{20,4096}={0,2}", key):
            QMessageBox.warning(self, "키 확인", "Google AI Studio에서 키 전체를 복사해 붙여넣어 주세요.")
            return
        self.store_gemini_key(key)

    def remove_gemini_key(self):
        self.store_gemini_key("")

    def store_gemini_key(self, key):
        try:
            save_gemini_key(key)
        except Exception:
            QMessageBox.warning(self, "저장 실패", "Gemini API 키 설정을 변경하지 못했습니다.")
        self.refresh_gemini_status()

    def import_key(self):
        name, _ = QFileDialog.getOpenFileName(self, "Google 인증 파일", "", "JSON (*.json)")
        if name:
            try:
                self.credential = str(import_google_credentials(name))
                self.credential_label.setText("현재 Windows 사용자용 암호화 저장 완료")
            except Exception:
                QMessageBox.warning(self, "등록 실패", "Google 인증 JSON 형식과 파일 접근 권한을 확인해 주세요.")

    def save(self):
        value = self.spreadsheet.text().strip()
        match = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", value)
        value = match.group(1) if match else value
        if not re.fullmatch(r"[A-Za-z0-9_-]{15,}", value) or not Path(self.credential).is_file():
            QMessageBox.warning(self, "설정 확인", "스프레드시트와 Google 인증 파일을 모두 등록해 주세요.")
            return
        self.settings.setdefault("google", {}).update(
            spreadsheet_id=value, credentials_path=self.credential)
        self.settings.setdefault("automation", {})["allow_unattended_inventory_clear"] = self.unattended.isChecked()
        revenue = self.settings.setdefault("revenue", {})
        revenue["enabled"] = self.revenue_enabled.isChecked()
        revenue_document = self.revenue_document.text().strip()
        match = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", revenue_document)
        revenue_document = match.group(1) if match else revenue_document
        if not re.fullmatch(r"20[0-9]{2}", self.revenue_year.text()) or (
                revenue_document and not re.fullmatch(r"[A-Za-z0-9_-]{15,}", revenue_document)):
            QMessageBox.warning(self, "설정 확인", "매출관리 연도와 스프레드시트 링크를 확인해 주세요.")
            return
        if revenue_document:
            revenue.setdefault("spreadsheets", {})[self.revenue_year.text()] = revenue_document
        save_settings(self.path, self.settings)
        self.accept()


class UpdateBridge(QObject):
    request = Signal(str)


class Dashboard(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = ensure_config()
        self.setWindowTitle(f"MRA · 오전 루틴 자동화 {VERSION}")
        self.setWindowIcon(QIcon(str(resources() / "assets" / "mra.ico")))
        self.resize(1100, 760)
        self.process = None
        self.keeper_process = None
        self.closing = False
        self._scheduled_active = False
        self.output_buffer = ""
        self.login_site = None
        self.waiting_for_login = False
        self.latest_run = None
        self.follow_latest = True
        self.report_name = "manifest.json"
        self.run_active = False
        self.force_test = False
        self.run_baseline = {}
        self.expected_tasks = {}
        self.login_help = QLabel("")
        self.login_help.setWordWrap(True)
        content = QWidget()
        self.setCentralWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(48, 48))
        header.addWidget(mark)
        heading = QLabel("오전 루틴 자동화")
        heading.setObjectName("heading")
        header.addWidget(heading)
        header.addStretch()
        version = QLabel(f"MRA  {VERSION}")
        version.setObjectName("muted")
        header.addWidget(version)
        self.update_button = QPushButton("업데이트 확인")
        self.update_button.clicked.connect(self.check_update)
        from .update_integration import installation
        self.update_button.setVisible(bool(installation()))
        header.addWidget(self.update_button)
        layout.addLayout(header)
        panel = QWidget()
        panel.setObjectName("runPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(16, 12, 16, 14)
        panel_layout.setSpacing(8)
        self.status = QLabel("실행할 작업을 선택해 주세요")
        self.status.setObjectName("runStatus")
        self.status.setWordWrap(True)
        panel_layout.addWidget(self.status)
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        self.summary.setWordWrap(True)
        panel_layout.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        panel_layout.addWidget(self.progress)
        row = QHBoxLayout()
        self.action_buttons = []
        for label, callback in (
            ("오전 루틴 실행", self.run_today),
            ("쓰기 전 검증", lambda: self.run_today(dry_run=True)),
            ("강제 테스트", self.run_force_test),
            ("실패 지점부터 계속", self.resume),
        ):
            button = QPushButton(label)
            if callback == self.run_today:
                button.setObjectName("primary")
            button.clicked.connect(callback)
            row.addWidget(button)
            self.action_buttons.append(button)
        row.addStretch()
        self.show_browser = QCheckBox("브라우저 보기")
        row.addWidget(self.show_browser)
        panel_layout.addLayout(row)
        layout.addWidget(panel)
        revenue_row = QHBoxLayout()
        for title, callback in (
            ("전일 매출관리", self.run_revenue),
            ("매출관리 검증", lambda: self.run_revenue(dry_run=True)),
            ("과거 날짜 매출관리", lambda: self.run_revenue(select_date=True)),
            ("매출관리 문서 열기", self.open_revenue_document),
            ("매출관리 원본 열기", self.open_revenue_source),
        ):
            control = QPushButton(title)
            control.clicked.connect(callback)
            revenue_row.addWidget(control)
            self.action_buttons.append(control)
        layout.addLayout(revenue_row)
        login_row = QHBoxLayout()
        login_row.addWidget(QLabel("계정 로그인"))
        for site, title in (("playauto", "플레이오토"), ("bomnal", "쿠팡 봄날"), ("mitchu", "쿠팡 믿추")):
            button = QPushButton(title)
            button.setAccessibleName(title + " 로그인")
            button.clicked.connect(lambda checked=False, selected=site: self.login(selected))
            login_row.addWidget(button)
            self.action_buttons.append(button)
        self.login_done = QPushButton("브라우저 로그인 완료")
        self.login_done.setEnabled(False)
        self.login_done.hide()
        self.login_done.clicked.connect(self.finish_login)
        login_row.addWidget(self.login_done)
        layout.addLayout(login_row)
        keeper_row = QHBoxLayout()
        self.keep_sessions = QCheckBox("상주 운영 · 10분마다 로그인 점검")
        keeper_row.addWidget(self.keep_sessions)
        self.keeper_status = QLabel("꺼짐")
        self.keeper_status.setWordWrap(True)
        keeper_row.addWidget(self.keeper_status, 1)
        layout.addLayout(keeper_row)
        self.keep_sessions.toggled.connect(self.toggle_keeper)
        layout.addWidget(self.login_help)
        self.route = TaskRoute()
        layout.addWidget(self.route, 2)
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.hide()
        self.log_toggle = QPushButton("상세 로그 보기")
        self.log_toggle.setCheckable(True)
        self.log_toggle.toggled.connect(self.toggle_log)
        layout.addWidget(self.log_toggle)
        layout.addWidget(self.output, 1)
        bottom = QHBoxLayout()
        for label, callback in (
            ("설정", self.settings),
            ("연결 확인", lambda: self.start(["check", "--config", str(self.config)])),
            ("예약 실행 등록", self.schedule),
            ("실행 폴더 열기", self.open_run_folder),
            ("로그 열기", self.open_logs),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            bottom.addWidget(button)
            self.action_buttons.append(button)
        layout.addLayout(bottom)
        self.setStyleSheet(
            "QMainWindow {background: #f4f3fa;} QLabel, QCheckBox {color: #201c3d;}"
            "QLabel#heading {font-size: 27px; font-weight: 700;} QLabel#muted {color: #56516d;}"
            "QLabel#runStatus {font-size: 17px; font-weight: 700;}"
            "QWidget#runPanel {background: #ffffff; border: 1px solid #dedbed; border-radius: 12px;}"
            "QPushButton {background: #fff; color: #252140; border: 1px solid #d7d3e7;"
            "border-radius: 7px; padding: 8px 12px;}"
            "QPushButton:hover {background: #eeebfb;} QPushButton:focus {border-color: #5140b5;}"
            "QPushButton:pressed, QPushButton:checked {background: #ded8f8;}"
            "QPushButton:disabled {background: #efedf5; color: #6b657a;}"
            "QPushButton#primary:enabled {background: #4937ad; color: white; font-weight: 700;}"
            "QPushButton#primary:hover {background: #39278f;}"
            "QProgressBar {background: #e6e0fa; border: none;} QProgressBar::chunk {background: #5945c2;}"
            "QTextEdit, QScrollArea#taskRoute {background: #fff; color: #252140;"
            "border: 1px solid #dedbed; border-radius: 8px;}"
            "QWidget#routeBody {background: #fff;}"
            "QWidget#routeCard {background: #f7f6fc; border: 1px solid #ece9f5; border-radius: 8px;}"
            "QLabel#routeName {font-weight: 700;}")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_report)
        self.timer.timeout.connect(self.refresh_keeper)
        self.timer.start(2000)
        self.load_latest()
        settings = yaml.safe_load(self.config.read_text(encoding="utf-8-sig"))
        self.keep_sessions.setChecked(settings.get("automation", {}).get("keep_sessions") is True)

    def load_latest(self):
        self.select_latest_report()
        self.refresh_report()

    def select_latest_report(self):
        root = user_root() / "data" / "runs"
        folders = [p for p in root.iterdir() if p.is_dir()] if root.exists() else []
        candidates = []
        for folder in folders:
            try:
                day = date.fromisoformat(folder.name[:10])
            except ValueError:
                continue
            for name in ("manifest.json", "revenue.json", "dry-run.json", "revenue-dry-run.json"):
                path = folder / name
                if path.is_file():
                    candidates.append((day, "dry-run" not in name, path.stat().st_mtime_ns, path))
        if candidates:
            path = max(candidates, key=lambda item: item[:3])[3]
            self.latest_run = path.parent
            self.report_name = path.name
            self.run_baseline = {}

    def check_update(self):
        if self.process:
            QMessageBox.information(self, "작업 중", "진행 중인 작업이 완료된 뒤 업데이트를 확인하세요.")
            return
        if QMessageBox.question(self, "업데이트 확인", "MRA와 로그인 유지 기능을 정상 종료한 뒤 서명된 업데이트를 확인합니다. 계속할까요?") != QMessageBox.StandardButton.Yes:
            return
        try:
            from .update_integration import request_update
            request_update()
        except (OSError, RuntimeError) as error:
            QMessageBox.warning(self, "업데이트 실행 실패", str(error))
            return
        self.close()

    def external_request(self, command):
        if command == "activate":
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def dispatch_scheduled(self):
        if self.process or self.closing or self._scheduled_active:
            return
        path = user_root() / "scheduled-request.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("date") != datetime.now(SEOUL).date().isoformat() or data.get("status") not in {"pending", "running"}:
                return
            from .core import atomic_json
            atomic_json(path, {**data, "status": "running"})
            self._scheduled_active = True
            self.run_today(scheduled=True)
        except (OSError, ValueError):
            return

    def toggle_log(self, visible):
        self.output.setVisible(visible)
        self.log_toggle.setText("상세 로그 숨기기" if visible else "상세 로그 보기")

    def toggle_keeper(self, enabled):
        try:
            settings = yaml.safe_load(self.config.read_text(encoding="utf-8-sig"))
            settings.setdefault("automation", {})["keep_sessions"] = enabled
            save_settings(self.config, settings)
        except (OSError, yaml.YAMLError):
            QMessageBox.warning(self, "설정 저장 실패", "상주 운영 설정을 저장하지 못했습니다.")
            return
        if enabled:
            self.start_keeper()
        elif self.keeper_process:
            (user_root() / "keeper.stop").touch()
            self.keeper_status.setText("브라우저 종료 중")

    def start_keeper(self):
        if self.keeper_process or self.closing:
            return
        process = QProcess(self)
        program, arguments = child_command(["keep-sessions"])
        process.setProgram(program)
        process.setArguments(arguments)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(lambda: process.readAllStandardOutput())
        process.finished.connect(self.keeper_finished)
        process.errorOccurred.connect(self.keeper_error)
        self.keeper_process = process
        self.keeper_status.setText("계정별 브라우저 준비 중")
        process.start()

    def keeper_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.keeper_finished(2, None)

    def keeper_finished(self, code, status):
        if self.keeper_process:
            self.keeper_process.deleteLater()
            self.keeper_process = None
        self.keeper_status.setText("상주 종료" if code == 0 else "상주 실행 오류 · 로그를 확인하세요")
        if self.closing:
            self.close()
        elif self.keep_sessions.isChecked():
            QTimer.singleShot(30000, self.restart_keeper)

    def restart_keeper(self):
        if self.keep_sessions.isChecked():
            self.start_keeper()

    def refresh_keeper(self):
        if not self.keeper_process:
            return
        try:
            data = json.loads((user_root() / "keeper-status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data["state"] == "PAUSED":
            self.keeper_status.setText("수집·로그인 작업에 브라우저를 넘겨주는 중")
            return
        labels = {"playauto": "플레이오토", "bomnal": "봄날", "mitchu": "믿추"}
        states = []
        for site, title in labels.items():
            account = data.get("accounts", {}).get(site, {})
            error = account.get("error")
            value = ("정상" if account.get("status") == "READY" else
                     "자동 로그인 재시도 대기" if error == "AUTO_LOGIN_COOLDOWN" else
                     "자동 로그인 실패 · 창 확인" if error == "AUTO_LOGIN_REQUIRES_ATTENTION" else
                     "로그인 입력란 확인 필요" if error == "LOGIN_FORM_UNVERIFIED" else
                     "재로그인 필요" if error in {"AUTH_MANUAL_REQUIRED", "AUTH_OR_ACCOUNT_UNVERIFIED"} else
                     "접속 거부" if error == "SITE_ACCESS_DENIED" else
                     "확인 필요" if account else "점검 중")
            checked = account.get("checked_at", "")[11:16]
            if account.get("retry_at"):
                value = "재시도 " + account["retry_at"][11:16] + " 이후"
            states.append(f"{title} {value}" + (f" ({checked})" if checked else ""))
        if data["state"] == "IDLE":
            states.append("브라우저 종료 · 다음 점검 대기")
        self.keeper_status.setText(" · ".join(states))

    def settings(self):
        SettingsDialog(self, self.config).exec()

    def start(self, arguments, *, site=None):
        if self.process:
            return
        self.follow_latest = False
        self.output.clear()
        self.output_buffer = ""
        self.waiting_for_login = False
        self.run_active = arguments[0] in {"run", "revenue"}
        if arguments[0] == "run" and self.show_browser.isChecked():
            arguments = [*arguments, "--headed"]
        if self.run_active:
            self.force_test = "--force-test" in arguments
            self.run_baseline = {
                name: (self.latest_run / name).stat().st_mtime_ns
                for name in (self.report_name, "collection.json")
                if (self.latest_run / name).exists()
            }
            self.expected_tasks = {}
            try:
                day = datetime.fromisoformat(self.latest_run.name[:10]).date()
                settings = yaml.safe_load(self.config.read_text(encoding="utf-8-sig"))
                calendar = load_calendar(settings, self.config.parent)
                keys = [source.key for source in expected_sources(day, calendar)]
                keys.extend(f"{kind}:{day}" for kind in (
                    "inventory-replace", "inventory-updated", "sales-updated", "timestamp"))
                self.expected_tasks = dict.fromkeys(keys, {})
                if arguments[0] == "revenue":
                    target = arguments[arguments.index("--target-date") + 1]
                    self.expected_tasks = {f"revenue:{target}": {}}
            except (OSError, ValueError, AttributeError, yaml.YAMLError):
                pass
        self.login_site = site
        self.process = QProcess(self)
        program, command = child_command(arguments)
        self.process.setProgram(program)
        self.process.setArguments(command)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONUNBUFFERED", "1")
        self.process.setProcessEnvironment(env)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        for button in self.action_buttons:
            button.setEnabled(False)
        self.login_done.setEnabled(False)
        self.progress.show()
        self.status.setText(
            self.running_title()
            if self.run_active else "실행 중 · 창을 유지해 주세요")
        if self.run_active:
            self.refresh_report()
        self.process.start()

    def read_output(self):
        if not self.process:
            return
        chunk = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.output.moveCursor(QTextCursor.MoveOperation.End)
        self.output.insertPlainText(chunk)
        self.output_buffer += chunk
        if self.login_site and "Enter를 누르세요" in self.output_buffer:
            self.output_buffer = ""
            self.waiting_for_login = True
            self.login_done.setEnabled(True)
            self.login_done.show()
            self.login_help.setText("열린 브라우저에서 지정한 계정으로 로그인한 뒤 ‘브라우저 로그인 완료’를 누르세요.")
        if self.run_active and "PLAYAUTO_LOGIN_REQUIRED" in self.output_buffer:
            self.output_buffer = ""
            self.waiting_for_login = True
            self.login_done.setEnabled(True)
            self.login_done.show()
            self.status.setText("플레이오토 로그인 대기 중")
            self.login_help.setText("열린 브라우저에서 플레이오토에 로그인한 뒤 ‘브라우저 로그인 완료’를 누르세요. 같은 실행에서 수집을 이어갑니다.")
        if self.run_active and "PLAYAUTO_SESSION_VERIFIED" in self.output_buffer:
            self.output_buffer = ""
            self.login_help.setText("플레이오토 로그인 확인 완료 · 수집 중")
            self.status.setText(self.running_title())

    def running_title(self):
        if self.report_name.startswith("revenue"):
            return "매출관리 검증 중" if "dry-run" in self.report_name else "전일 매출관리 실행 중"
        if self.force_test:
            return "강제 테스트 실행 중 · 새 파일 수집 및 시트 갱신"
        return "쓰기 전 검증 중" if self.report_name == "dry-run.json" else "오전 루틴 실행 중"

    def finish_login(self):
        if self.process and self.waiting_for_login:
            self.waiting_for_login = False
            self.process.write(b"\n")
            self.login_done.setEnabled(False)
            self.login_help.setText("로그인 상태를 확인하고 세션을 저장하고 있습니다.")
            if self.run_active:
                self.status.setText("플레이오토 로그인 확인 중 · 수집 재개 대기")

    def finished(self, code, status):
        if not self.process:
            return
        self.read_output()
        self.process.deleteLater()
        self.process = None
        self.login_done.setEnabled(False)
        self.login_done.hide()
        self.progress.hide()
        for button in self.action_buttons:
            button.setEnabled(True)
        if self.run_active:
            dry_run = "dry-run" in self.report_name
            if code == 0:
                title = "검증 완료 · 이번 실행에서 시트에 쓰지 않았습니다" if dry_run else "오전 루틴 완료"
            else:
                title = ("검증 종료 · 확인 필요 · 이번 실행에서 시트에 쓰지 않았습니다"
                         if dry_run else "오전 루틴 종료 · 확인 필요")
                if not self.read_report(self.report_name).get("tasks"):
                    title += " · 상세 로그를 확인해 주세요"
            if self.force_test:
                title = "강제 테스트 완료" if code == 0 else "강제 테스트 종료 · 확인 필요"
            if self.report_name.startswith("revenue"):
                title = ("매출관리 검증 완료" if dry_run else "전일 매출관리 완료") if code == 0 else "전일 매출관리 · 확인 필요"
            self.status.setText(title)
        else:
            self.status.setText("완료" if code == 0 else "확인 필요 · 상세 로그를 확인해 주세요")
        self.login_help.setText("")
        self.refresh_report()
        self.run_active = False
        self.follow_latest = self.report_name == "manifest.json"
        if self._scheduled_active:
            from .core import atomic_json
            try:
                atomic_json(user_root() / "scheduled-request.json", {"date": datetime.now(SEOUL).date().isoformat(), "status": "completed", "exit_code": code})
            except OSError:
                pass
            self._scheduled_active = False
        QApplication.beep()

    def process_error(self, error):
        if self.process and error == QProcess.ProcessError.FailedToStart:
            self.output.append("PROGRAM_START_FAILED")
            self.finished(2, None)

    def run_today(self, checked=False, *, dry_run=False, scheduled=False):
        self.report_name = "dry-run.json" if dry_run else "manifest.json"
        self.latest_run = user_root() / "data" / "runs" / datetime.now(SEOUL).date().isoformat()
        args = ["run", "--config", str(self.config), "--run-dir", str(self.latest_run),
                "--replace-inventory", "--playauto-login"]
        if scheduled:
            args.remove("--playauto-login")
            args.append("--scheduled")
        if dry_run:
            args.append("--dry-run")
        self.start(args)

    def run_revenue(self, checked=False, *, dry_run=False, select_date=False, target=None):
        if target is None:
            target = datetime.now(SEOUL).date() - timedelta(days=1)
        if select_date:
            value, accepted = QInputDialog.getText(
                self, "과거 날짜 매출관리", "집계 날짜 YYYY-MM-DD", text=target.isoformat())
            if not accepted:
                return
            try:
                target = date.fromisoformat(value.strip())
            except ValueError:
                QMessageBox.warning(self, "날짜 확인", "YYYY-MM-DD 형식으로 입력해 주세요.")
                return
        folder = user_root() / "data" / "runs" / datetime.now(SEOUL).date().isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        self.latest_run = folder
        self.report_name = "revenue-dry-run.json" if dry_run else "revenue.json"
        args = ["revenue", "--target-date", target.isoformat(), "--run-dir", str(folder),
                "--config", str(self.config)]
        if dry_run:
            args.append("--dry-run")
        self.start(args)

    def open_revenue_document(self):
        import webbrowser
        settings = yaml.safe_load(self.config.read_text(encoding="utf-8-sig"))
        report = self.read_report(self.report_name) if self.latest_run else {}
        targets = [key.rsplit(":", 1)[-1] for key in report.get("tasks", {}) if key.startswith("revenue:")]
        year = targets[-1][:4] if targets else str((datetime.now(SEOUL).date() - timedelta(days=1)).year)
        document = settings.get("revenue", {}).get("spreadsheets", {}).get(year)
        if not document:
            QMessageBox.information(self, "설정 필요", "설정에서 해당 연도의 매출관리 링크를 등록해 주세요.")
            return
        webbrowser.open("https://docs.google.com/spreadsheets/d/" + document)

    def open_revenue_source(self):
        report = self.read_report(self.report_name) if self.latest_run else {}
        choices = {}
        for key, task in report.get("tasks", {}).items():
            evidence = task.get("evidence", {})
            name = evidence.get("path")
            if key.startswith("revenue-file-") and name and Path(name).is_file():
                choices[TASK_NAMES.get(key.split(":")[0], key) + " · " + Path(name).name] = name
        if not choices:
            QMessageBox.information(self, "원본 파일", "매출관리 검증 또는 실행 후 확인된 원본을 열 수 있습니다.")
            return
        selected, accepted = QInputDialog.getItem(self, "원본 파일", "열 파일 선택", list(choices), 0, False)
        if accepted:
            os.startfile(choices[selected])

    def run_force_test(self):
        if QMessageBox.question(
                self, "강제 테스트",
                "이번 실행의 파일을 새로 다운로드하고 연결된 Google 시트에 실제로 반영합니다.\n"
                "판매와 물류배송은 조회일의 기존 데이터를 교체하고, 재고는 현재 데이터로 갱신합니다.\n"
                "계속하시겠습니까?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.report_name = "manifest.json"
        name = f"{datetime.now(SEOUL):%Y-%m-%d}-force-{uuid4().hex[:12]}"
        self.latest_run = user_root() / "data" / "runs" / name
        self.start(["run", "--config", str(self.config), "--run-dir", str(self.latest_run),
                    "--replace-inventory", "--playauto-login", "--force-test"])

    def resume(self):
        if self.report_name.startswith("revenue"):
            report = self.read_report(self.report_name)
            targets = [key.rsplit(":", 1)[-1] for key in report.get("tasks", {}) if key.startswith("revenue:")]
            target = date.fromisoformat(targets[-1]) if targets else None
            self.run_revenue(dry_run="dry-run" in self.report_name, target=target)
            return
        initial = str(self.latest_run or user_root())
        name, _ = QFileDialog.getOpenFileName(self, "재개할 실행의 inputs.json 선택", initial, "JSON (inputs.json)")
        if name:
            self.report_name = "manifest.json"
            self.latest_run = Path(name).parent
            args = ["run", "--config", str(self.config), "--run-dir", str(self.latest_run),
                    "--replace-inventory", "--playauto-login"]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}-force-[0-9a-f]{12}", self.latest_run.name):
                args.append("--force-test")
            if not (self.latest_run / "collection.json").exists():
                args.append("--process-only")
            self.start(args)

    def login(self, site):
        args = ["browser", "login", "--site", site, "--config", str(self.config)]
        if site != "playauto":
            settings = yaml.safe_load(self.config.read_text(encoding="utf-8-sig"))
            channel = settings.get("browser", {}).get(site, {}).get("channel", "chrome")
            args.extend(["--channel", channel, "--persistent"])
        self.start(args, site=site)

    def schedule(self):
        time, ok = QInputDialog.getText(self, "예약 실행", "매일 실행할 시각 HH:mm", text="06:30")
        if ok and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time):
            self.start(["schedule", "--time", time, "--config", str(self.config)])

    def open_logs(self):
        folder = user_root() / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))

    def open_run_folder(self):
        folder = self.latest_run
        os.startfile(str(folder if folder and folder.is_dir() else user_root()))

    def read_report(self, name):
        path = self.latest_run / name
        try:
            if path.stat().st_mtime_ns == self.run_baseline.get(name):
                return {}
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def refresh_report(self):
        if self.follow_latest and not self.process and not self.run_active:
            self.select_latest_report()
        if not self.latest_run:
            return
        report = self.read_report(self.report_name)
        dry_run = "dry-run" in self.report_name
        tasks = {}
        if self.run_active and self.process:
            tasks.update(self.expected_tasks)
        if (self.run_active or not report) and not self.report_name.startswith("revenue"):
            collection = self.read_report("collection.json")
            for name, state in collection.get("status", {}).items():
                tasks[name] = {"status": "DOWNLOADED" if name in collection.get("files", {}) else state}
            for name, error in collection.get("errors", {}).items():
                tasks[name] = {"status": "FAILED", "error_code": error}
        tasks.update(report.get("tasks", {}))
        if not (self.run_active and self.process):
            tasks = {key: ({**details, "status": "INTERRUPTED"}
                           if details.get("status") in {"PREPARING", "PROCESSING", "REQUESTED"}
                           else details) for key, details in tasks.items()}
        states = [details.get("status") for details in tasks.values()]
        applied = sum(d.get("status") == "SUCCESS" and bool(d.get("written_range")) for d in tasks.values())
        attention = sum(s in {"FAILED", "BLOCKED", "NEEDS_CONFIRMATION", "INTERRUPTED"} for s in states)
        mode = "쓰기 전 검증" if dry_run else "시트 반영 실행"
        if self.report_name.startswith("revenue"):
            mode = "매출관리 검증" if dry_run else "전일 매출관리"
        if report.get("force_test") or (self.run_active and self.force_test):
            mode = "강제 테스트 · 실제 시트 반영"
        targets = sorted({key.split(":")[-1] for key in tasks if key.startswith("revenue:")})
        date_label = f"실행일 {report.get('run_date', self.latest_run.name[:10])}"
        if targets:
            date_label += " · 매출 대상 " + ", ".join(targets)
        parts = [date_label + " · " + mode]
        if dry_run:
            parts.extend(("이번 실행의 시트 쓰기 없음", f"반영 예정 {states.count('PLANNED')}건"))
        else:
            parts.append(f"시트 반영 완료 {applied}건")
        parts.extend((f"기반영 확인 {states.count('SKIPPED_DUPLICATE')}건", f"확인 필요 {attention}건"))
        if not tasks:
            parts.append("작업 결과 없음")
        self.summary.setText("  |  ".join(parts))
        if self.follow_latest and not self.process and not self.run_active and tasks:
            self.status.setText("최근 실행 · 확인 필요" if attention else "최근 실행 완료 · 결과 확인")
        self.route.show_tasks(tasks, dry_run)

    def closeEvent(self, event):
        if self.process:
            QMessageBox.information(self, "실행 중", "진행 중인 작업이 끝난 뒤 창을 닫아 주세요.")
            event.ignore()
        else:
            if self.keeper_process:
                self.closing = True
                (user_root() / "keeper.stop").touch()
                self.keeper_status.setText("상주 브라우저 정리 후 종료합니다")
                event.ignore()
            else:
                event.accept()


def main():
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MRA.MorningRoutineAutomation")
    app = QApplication.instance() or QApplication(sys.argv)
    configure_fonts(app)
    app.setApplicationName("MorningRoutineAutomation")
    window = Dashboard()
    window.show()
    from .update_integration import start_ipc, installation
    if installation():
        window.update_bridge = UpdateBridge(window)
        window.update_bridge.request.connect(window.external_request)
        start_ipc(window.update_bridge.request.emit)
        window.schedule_timer = QTimer(window)
        window.schedule_timer.timeout.connect(window.dispatch_scheduled)
        window.schedule_timer.start(1000)
    return app.exec()
