"""Cổng an toàn trước khi GitHub Actions ghi MENU. Không ghi giá bán.

``--verify-backup`` mới ghi tab backup bền, và chỉ ghi tab đó.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from shop_integration.combined_quote import (
    MENU_HEADERS,
    TAB_MANUAL,
    hidden_menu_product_rows,
    manual_quote_rows,
)
from shop_integration.config import LEGACY_SPREADSHEET_ENV, Settings
from shop_integration.content_overrides import OverrideStoreError, load_override_store
from shop_integration.errors import BackupError, MenuLayoutError
from shop_integration.menu_expand import menu_expansion_shift, menu_selector_span
from shop_integration.menu_layout import (
    MENU_TAB,
    MenuBaseline,
    MenuCapacity,
    column_index,
    load_menu_baseline,
    menu_formatting_diff,
    menu_structure_diff,
    read_menu_baseline,
)
from shop_integration.menu_region_backup import (
    OFFICIAL_SPREADSHEET_ID,
    assert_official_spreadsheet,
    store_region_backup,
)
from shop_integration.sheet_io import column_letter
from shop_integration.workspace import open_sheets

RENDER_HEALTH_URL = "https://shopbmsx.onrender.com/health"
REQUIRED_MERGE_COUNT = 62
DEFAULT_BASELINE = Path("data") / "menu-baseline.json"
MENU_SELECTOR_COLUMN = column_index("K")
MENU_PANEL_COLUMN = column_index("J")


def baseline_path() -> Path:
    raw = os.environ.get("MENU_BASELINE_FILE", "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            from shop_integration.config import PROJECT_ROOT

            return (PROJECT_ROOT / candidate).resolve()
        return candidate.resolve()
    from shop_integration.config import PROJECT_ROOT

    return (PROJECT_ROOT / DEFAULT_BASELINE).resolve()


def run_preflight(settings: Settings, *, verify_backup: bool) -> int:
    blockers: list[str] = []
    notes: list[str] = []
    _check_flags(blockers, notes)
    _check_secrets(settings, blockers, notes)
    _check_overrides(blockers, notes)
    _check_sources_workflow(blockers)
    gateway = None
    try:
        assert_official_spreadsheet(settings.spreadsheet_id)
        notes.append("GOOGLE_SPREADSHEET_ID khớp spreadsheet chính thức.")
    except BackupError as exc:
        blockers.append(str(exc))
    if not blockers:
        try:
            gateway = open_sheets(settings)
        except Exception as exc:
            blockers.append(f"Không mở được Google Sheets: {type(exc).__name__}.")
            gateway = None
        if gateway is None:
            blockers.append("Thiếu kết nối Google Sheets.")
        else:
            _check_sheet_access(gateway, settings, blockers, notes)
            _check_baseline(gateway, settings, blockers, notes)
            _check_menu_table(gateway, settings, notes)
            _check_hidden_rows(gateway, settings, notes)
            if verify_backup and not blockers:
                _verify_backup(gateway, settings, blockers, notes)
            close = getattr(gateway, "close", None)
            if callable(close):
                close()
    _check_render(blockers, notes)
    for note in notes:
        print(note)
    if blockers:
        print("Preflight: FAIL")
        for item in blockers:
            print(f"- {item}")
        return 1
    print("Preflight: PASS")
    print("Backup bền: READY" if verify_backup else "Backup bền: chưa ghi trong preflight.")
    print("Render scheduler: OFF")
    return 0


def _check_flags(blockers: list[str], notes: list[str]) -> None:
    flags = {
        "ENABLE_PURCHASE": "false",
        "ENABLE_TELEGRAM": "false",
        "ENABLE_SCHEDULED_SYNC": "false",
        "ENABLE_SCHEDULED_MENU_LIVE": "false",
    }
    for name, expected in flags.items():
        current = os.environ.get(name, "").strip().lower()
        if current != expected:
            blockers.append(f"{name} phải là {expected}.")
        else:
            notes.append(f"{name}={expected}.")


def _check_secrets(settings: Settings, blockers: list[str], notes: list[str]) -> None:
    if settings.shop_xoai_non_api_key.get_secret_value().strip():
        notes.append("SHOP_XOAI_NON_API_KEY: có.")
    else:
        blockers.append("Thiếu SHOP_XOAI_NON_API_KEY.")
    if settings.spreadsheet_id.strip():
        notes.append("GOOGLE_SPREADSHEET_ID: có.")
    else:
        blockers.append("Thiếu GOOGLE_SPREADSHEET_ID.")
    legacy = settings.legacy_spreadsheet_env()
    if legacy:
        blockers.append(
            "Còn biến spreadsheet cũ: " + ", ".join(legacy) + ". Chỉ dùng GOOGLE_SPREADSHEET_ID."
        )
    else:
        notes.append("Không dùng NASTELE_SPREADSHEET_ID hay LAST_SPREADSHEET_ID.")
    if settings.nastele_api_key.get_secret_value().strip():
        notes.append("NASTELE_API_KEY: có. sync-menu không gọi API Nastele.")
    else:
        notes.append("NASTELE_API_KEY: không có. sync-menu không cần API Nastele.")
    path = os.environ.get("GOOGLE_CREDENTIALS_FILE", "./GOOGLE_CREDENTIALS_FILE.json")
    from shop_integration.config import resolve_credentials_path

    file_path = resolve_credentials_path(path)
    if not file_path.is_file():
        blockers.append("Thiếu file GOOGLE_CREDENTIALS_FILE.")
        return
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        blockers.append("GOOGLE_CREDENTIALS_FILE không phải JSON hợp lệ.")
        return
    if not isinstance(payload, dict) or payload.get("type") != "service_account":
        blockers.append("GOOGLE_CREDENTIALS_FILE không phải service account.")
        return
    if "BEGIN PRIVATE KEY" not in json.dumps(payload):
        blockers.append("Service account thiếu private key. Không in nội dung tệp.")
        return
    notes.append("Google credentials: service account, không in giá trị.")


def _check_overrides(blockers: list[str], notes: list[str]) -> None:
    try:
        store = load_override_store()
    except OverrideStoreError as exc:
        blockers.append(str(exc))
        return
    notes.append(f"Content override đọc được: {len(store.items)} mục.")
    _check_price_floors(blockers, notes)


def _check_price_floors(blockers: list[str], notes: list[str]) -> None:
    """File giá sàn hỏng chặn trước khi live sync, không để rơi về giá engine."""

    from shop_integration.price_floors import PriceFloorError, load_price_floors

    try:
        floors = load_price_floors()
    except PriceFloorError as exc:
        blockers.append(str(exc))
        return
    labels = ", ".join(f"{rule.label}={rule.min_price}" for rule in floors.rules)
    notes.append(
        f"Giá sàn bán lẻ đọc được: {len(floors.rules)} quy tắc" + (f" ({labels})." if labels else ".")
    )


def _check_sources_workflow(blockers: list[str]) -> None:
    from shop_integration.config import PROJECT_ROOT

    path = PROJECT_ROOT / ".github" / "workflows" / "sync-sources.yml"
    if not path.is_file():
        blockers.append("Thiếu workflow sync-sources.")
        return
    text = path.read_text(encoding="utf-8")
    if 'DRY_RUN: "false"' in text or "DRY_RUN: 'false'" in text:
        blockers.append("sync-sources đang tắt DRY_RUN. Không được có scheduler ghi thứ hai.")
    web = PROJECT_ROOT / "src" / "shop_integration" / "web.py"
    web_text = web.read_text(encoding="utf-8")
    if 'os.environ["ENABLE_SCHEDULED_SYNC"] = "false"' not in web_text:
        blockers.append("Render web không còn khóa ENABLE_SCHEDULED_SYNC.")
    if 'os.environ["ENABLE_SCHEDULED_MENU_LIVE"] = "false"' not in web_text:
        blockers.append("Render web không còn khóa ENABLE_SCHEDULED_MENU_LIVE.")


def _check_sheet_access(gateway: Any, settings: Settings, blockers: list[str], notes: list[str]) -> None:
    try:
        titles = gateway.list_sheet_titles(settings.spreadsheet_id)
    except Exception as exc:
        blockers.append(f"Không đọc được spreadsheet: {type(exc).__name__}.")
        return
    if "MENU" not in titles:
        blockers.append("Spreadsheet chính thức không có tab MENU.")
        return
    notes.append(f"Google Sheets đọc được. Số tab: {len(titles)}.")


def _check_baseline(gateway: Any, settings: Settings, blockers: list[str], notes: list[str]) -> None:
    path = baseline_path()
    if not path.is_file():
        blockers.append(f"Thiếu baseline MENU đã xác minh: {path.name}.")
        return
    try:
        saved = load_menu_baseline(path)
        current = read_menu_baseline(gateway, settings.spreadsheet_id, MENU_HEADERS)
    except (MenuLayoutError, OSError, UnicodeError) as exc:
        blockers.append(f"Baseline MENU không dùng được: {exc}")
        return
    if saved.merge_count != REQUIRED_MERGE_COUNT or current.merge_count != REQUIRED_MERGE_COUNT:
        blockers.append(
            f"MENU phải giữ {REQUIRED_MERGE_COUNT} vùng gộp. "
            f"Baseline {saved.merge_count}, hiện tại {current.merge_count}."
        )
    capacity = MenuCapacity.from_baseline(current)
    if not _has_selector_dropdown(current, capacity):
        blockers.append("Thiếu dropdown chọn sản phẩm trỏ đúng vùng sản phẩm A:B.")
    if not _has_panel_formulas(current, capacity):
        blockers.append("Thiếu công thức bảng chi tiết trỏ đúng vùng sản phẩm.")
    if saved.headers != list(MENU_HEADERS):
        blockers.append("Baseline MENU không đúng dòng tiêu đề A:H.")
    differences = menu_structure_diff(saved, current, include_formatting=False)
    cosmetic = menu_formatting_diff(saved, current)
    shift_rows = _shift_rows(saved, current) if (differences or cosmetic) else None
    if differences and shift_rows:
        notes.append(
            f"MENU tự mở rộng {shift_rows} dòng so với baseline. "
            "Merge, công thức, dropdown, vùng bảo vệ khớp đúng phép dịch dòng."
        )
    elif differences:
        shown = "; ".join(differences[:5])
        blockers.append(f"MENU lệch baseline đã xác minh: {shown}")
    else:
        notes.append(
            f"Baseline khớp cấu trúc Google. merge={current.merge_count}, "
            f"công thức={len(current.formulas)}, dropdown={len(current.data_validations)}, "
            f"vùng chọn={capacity.selector_span or 'không rõ'}."
        )
    if cosmetic:
        shown = "; ".join(item.rstrip(". ") for item in cosmetic[:5])
        if len(cosmetic) > 5:
            shown += f" (+{len(cosmetic) - 5} mục nữa)"
        notes.append(
            f"Giao diện MENU khác baseline (không chặn ghi): {shown}. "
            "Đây là khổ cột/định dạng điều kiện, không phải vùng ghi sản phẩm. "
            "Xác minh là thay đổi có chủ ý; muốn trả khổ cột chuẩn thì chạy "
            "`sync-menu-restore` (docs/operations.md 6.5)."
        )


def _check_menu_table(gateway: Any, settings: Settings, notes: list[str]) -> None:
    """Nêu tên Google Sheets Table đang bật trên MENU. Chỉ đọc, không chặn."""

    reader = getattr(gateway, "get_sheet_tables", None)
    if not callable(reader):
        return
    try:
        tables = reader(settings.spreadsheet_id, MENU_TAB)
    except Exception:
        return
    for table in tables if isinstance(tables, list) else []:
        if not isinstance(table, dict):
            continue
        name = str(table.get("name") or "(không tên)")
        span = _table_span(table.get("range"))
        notes.append(
            f"CẢNH BÁO: MENU có Google Sheets Table '{name}' phủ {span}. "
            "Table tự thêm dòng tiêu đề, auto-fit khổ cột và chặn xóa dòng tiêu đề; "
            "xóa Table khi đã có backup rồi chạy `sync-menu-restore` "
            "(docs/operations.md 6.4)."
        )


def _check_hidden_rows(gateway: Any, settings: Settings, notes: list[str]) -> None:
    """Nêu dòng MENU đang bị ẩn. Chỉ đọc, không chặn: sync-menu tự hiện lại.

    Chỉ cảnh báo khi dòng ẩn là sản phẩm nhập tay NASTELEID, vì đó là lỗi làm
    sản phẩm "biến mất" khỏi menu. Dòng API bị ẩn là lựa chọn của chủ shop nên
    chỉ ghi chú, không hù người vận hành.
    """

    reader = getattr(gateway, "get_hidden_rows", None)
    if not callable(reader):
        return
    try:
        hidden = reader(settings.spreadsheet_id, MENU_TAB)
    except Exception:
        return
    if not isinstance(hidden, list) or not hidden:
        notes.append("MENU không có dòng nào bị ẩn.")
        return
    listed = _rows_text(hidden)
    manual = _hidden_manual_rows(gateway, settings, hidden)
    if not manual:
        notes.append(
            f"MENU đang ẩn {len(hidden)} dòng API ({listed}) theo lựa chọn của chủ "
            "shop; sync-menu giữ nguyên, không tự hiện lại."
        )
        return
    notes.append(
        f"CẢNH BÁO: MENU đang ẩn {len(hidden)} dòng ({listed}), trong đó "
        f"{_rows_text(manual)} là sản phẩm nhập tay NASTELEID. Dòng ẩn vẫn đủ dữ "
        "liệu nhưng khách không thấy gói nào; sync-menu tự hiện lại các dòng "
        "nhập tay này."
    )


def _hidden_manual_rows(gateway: Any, settings: Settings, hidden: list[int]) -> list[int]:
    """Dòng ẩn khớp sản phẩm nhập tay NASTELEID. Lỗi đọc thì coi như không rõ."""

    try:
        grid = gateway.get_values(settings.spreadsheet_id, f"'{MENU_TAB}'!A1:H")
        manual_grid = gateway.get_values(
            settings.spreadsheet_id, f"'{TAB_MANUAL}'!A1:ZZ"
        )
        manual_rows, _manual_note = manual_quote_rows(
            [row for row in manual_grid if isinstance(row, list)]
        )
        return hidden_menu_product_rows(grid, hidden, manual_rows)
    except Exception:
        return []


def _rows_text(rows: list[int]) -> str:
    """Liệt kê số dòng, cắt bớt để ghi chú preflight không quá dài."""

    listed = ", ".join(str(row) for row in rows[:20])
    if len(rows) > 20:
        listed += f", … (+{len(rows) - 20} dòng)"
    return listed


def _table_span(span: object) -> str:
    """A1 của range Table (0-based) để ghi chú preflight đọc được."""

    if not isinstance(span, dict):
        return "vùng không rõ"
    try:
        start_row = int(span.get("startRowIndex") or 0) + 1
        end_row = int(span.get("endRowIndex") or 0)
        start_column = int(span.get("startColumnIndex") or 0)
        end_column = int(span.get("endColumnIndex") or 0) - 1
    except (TypeError, ValueError):
        return "vùng không rõ"
    if end_row < start_row or end_column < start_column:
        return "vùng không rõ"
    return (
        f"{column_letter(start_column)}{start_row}:"
        f"{column_letter(end_column)}{end_row}"
    )


def _shift_rows(saved: MenuBaseline, current: MenuBaseline) -> int | None:
    """Số dòng MENU đã tự mở rộng nếu hiện tại chỉ là baseline dịch xuống."""

    try:
        return menu_expansion_shift(saved, current)
    except Exception:
        return None


def _cell_row_column(cell: object) -> tuple[int | None, int | None]:
    match = re.match(r"^([A-Za-z]{1,3})(\d+)$", str(cell or "").strip())
    if match is None:
        return None, None
    return int(match.group(2)), column_index(match.group(1))


def _validation_row_column(item: dict[str, Any]) -> tuple[int | None, int | None]:
    cell = item.get("cell")
    if cell:
        return _cell_row_column(cell)
    return _cell_row_column(str(item.get("range") or "").split(":", 1)[0])


def _selector_span(baseline: MenuBaseline, capacity: MenuCapacity) -> str:
    """Vùng chọn lấy từ dropdown K của MENU, không lấy ``B2:E26`` chéo sheet của J."""

    start, end = menu_selector_span(baseline)
    if start is not None and end is not None:
        return f"B{start}:B{end}"
    return capacity.selector_span


def _has_selector_dropdown(baseline: MenuBaseline, capacity: MenuCapacity) -> bool:
    """Dropdown cột K phải trỏ đúng vùng chọn hiện tại, dù vùng đó đã dài ra."""

    span = _selector_span(baseline, capacity)
    if not span:
        return False
    for item in baseline.data_validations:
        row, column = _validation_row_column(item)
        if row is None or column != MENU_SELECTOR_COLUMN:
            continue
        for value in item.get("values") or []:
            text = value.get("userEnteredValue") if isinstance(value, dict) else value
            if span in str(text or "").replace("$", ""):
                return True
    return False


def _has_panel_formulas(baseline: MenuBaseline, capacity: MenuCapacity) -> bool:
    """Ít nhất hai công thức cột J phải VLOOKUP từ dòng sản phẩm đầu tiên."""

    start, _end = menu_selector_span(baseline)
    if start is None:
        start = capacity.selector_min_row
    if start is None:
        return False
    needle = f"B{start}:"
    hits = 0
    for item in baseline.formulas:
        row, column = _cell_row_column(item.get("cell"))
        if row is None or column != MENU_PANEL_COLUMN:
            continue
        if needle in str(item.get("formula") or "").replace("$", ""):
            hits += 1
    return hits >= 2


def _verify_backup(gateway: Any, settings: Settings, blockers: list[str], notes: list[str]) -> None:
    try:
        notes.append(
            store_region_backup(
                gateway,
                settings.spreadsheet_id,
                secrets=settings.secret_values(),
            )
        )
    except Exception as exc:
        blockers.append(f"Backup bền chưa READY. {exc}")


def _check_render(blockers: list[str], notes: list[str]) -> None:
    try:
        with urllib.request.urlopen(RENDER_HEALTH_URL, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        blockers.append("Không đọc được Render /health. Không bật ghi khi chưa chắc scheduler tắt.")
        return
    if payload.get("status") != "ok" or payload.get("dry_run") is not True:
        blockers.append("Render /health không còn dry-run.")
        return
    scheduled = payload.get("scheduled_sync") or {}
    if scheduled.get("enabled") or scheduled.get("started") or scheduled.get("live"):
        blockers.append("Render scheduler đang bật. Dừng để không có hai nguồn ghi MENU.")
        return
    notes.append("Render /health OK. Scheduler OFF. dry_run=true.")
