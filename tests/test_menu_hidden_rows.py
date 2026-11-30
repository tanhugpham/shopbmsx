"""Dòng MENU bị ẩn vẫn đủ dữ liệu nhưng khách không thấy gói nào.

Lỗi thực tế: 3 gói Slot Antigravity nhập tay trong NASTELEID nằm ở MENU dòng 14–16
nhưng bị ẩn bằng chuột phải, nên menu trông như mất sản phẩm. Test này khóa lại
việc sync tự hiện lại dòng nhập tay và không đụng dòng khác.
"""

from __future__ import annotations

from typing import Any

import pytest

from shop_integration.combined_quote import (
    MENU_HEADERS,
    QUOTE_HEADERS,
    TAB_MANUAL,
    TAB_MENU,
    hidden_menu_product_rows,
)
from shop_integration.menu_preflight import _check_hidden_rows
from shop_integration.menu_sync import _restore_hidden_manual_rows, run_menu_sync
from tests.conftest import make_settings
from tests.test_combined_quote import QuoteMemory
from tests.test_menu_sync import EmptyShop

SLOT = "Slot family Antigravity x20 Ultra 30D BHF dùng dc gemini 4 Argon"


class HiddenRowsMemory(QuoteMemory):
    """QuoteMemory cộng thuộc tính ẩn/hiện dòng như Google Sheets."""

    def __init__(
        self,
        titles: list[str],
        values: dict[str, list[list[Any]]],
        hidden: list[int] | None = None,
    ) -> None:
        super().__init__(titles, values)
        self.hidden = list(hidden or [])
        self.hide_requests: list[tuple[int, list[int], bool]] = []

    def get_hidden_rows(self, spreadsheet_id: str, title: str) -> list[int]:
        del spreadsheet_id, title
        return list(self.hidden)

    def set_rows_hidden(
        self,
        spreadsheet_id: str,
        sheet_id: int,
        rows: list[int],
        *,
        hidden: bool = True,
    ) -> int:
        del spreadsheet_id
        wanted = [int(row) for row in rows]
        self.hide_requests.append((sheet_id, wanted, hidden))
        if hidden:
            self.hidden = sorted(set(self.hidden) | set(wanted))
        else:
            self.hidden = [row for row in self.hidden if row not in set(wanted)]
        return len(wanted)


def _menu_grid() -> list[list[Any]]:
    return [
        ["DIGITAL STORE"],
        ["banner"],
        [],
        [],
        [],
        list(MENU_HEADERS) + ["", "WARRANTY POLICY"],
        ["🤖 SHOP XOÀI NON", "", "", "", "", "", "", "", "", "KEEP_SHOP"],
        ["SXN-01", "ChatGPT — Plus", "API mô tả", "1 Tháng", "BHF", 100, 2, "IN STOCK"],
        ["", "", "", "", "", "", "", ""],
        ["💎 NASTELE", "", "", "", "", "", "", ""],
        ["SXN-25", SLOT, "BHF dùng dc gemini", "30D", "BHF", 350000, 20, "IN STOCK"],
        ["ㅤ", "", "", "", "", "", "", ""],
    ]


def _manual_grid() -> list[list[Any]]:
    return [
        list(QUOTE_HEADERS),
        [1, SLOT, "BHF dùng dc gemini", "30D", "BHF", 350000, 20],
    ]


def _book(hidden: list[int] | None = None) -> HiddenRowsMemory:
    return HiddenRowsMemory(
        [TAB_MENU, TAB_MANUAL, "BAO_GIA", "BAO_GIA_TONG_HOP"],
        {TAB_MENU: _menu_grid(), TAB_MANUAL: _manual_grid()},
        hidden=[11] if hidden is None else hidden,
    )


def test_hidden_menu_product_rows_matches_only_manual_products() -> None:
    rows = hidden_menu_product_rows(_menu_grid(), [6, 7, 11, 99], [{"PRODUCT": SLOT}])
    assert rows == [11]


def test_hidden_menu_product_rows_ignores_rows_without_manual_match() -> None:
    assert hidden_menu_product_rows(_menu_grid(), [7], [{"PRODUCT": SLOT}]) == []
    assert hidden_menu_product_rows(_menu_grid(), [11], []) == []
    assert hidden_menu_product_rows(None, [11], [{"PRODUCT": SLOT}]) == []


def test_hidden_manual_row_is_revealed_and_other_rows_stay_hidden() -> None:
    gateway = _book(hidden=[7, 11])
    notes: list[str] = []
    errors: list[str] = []
    revealed = _restore_hidden_manual_rows(
        gateway,
        "last-id",
        live=True,
        notes=notes,
        errors=errors,
    )
    assert revealed == 1
    assert errors == []
    assert gateway.hide_requests == [(1, [11], False)]
    assert gateway.hidden == [7]
    assert any("Đã hiện lại 1 dòng nhập tay" in note for note in notes)


def test_dry_run_reports_hidden_manual_row_without_writing() -> None:
    gateway = _book(hidden=[11])
    notes: list[str] = []
    errors: list[str] = []
    revealed = _restore_hidden_manual_rows(
        gateway,
        "last-id",
        live=False,
        notes=notes,
        errors=errors,
    )
    assert revealed == 0
    assert gateway.hide_requests == []
    assert gateway.hidden == [11]
    assert any("Chạy thử chưa ghi" in note for note in notes)


def test_gateway_without_hidden_rows_support_is_skipped() -> None:
    gateway = QuoteMemory([TAB_MENU, TAB_MANUAL], {TAB_MENU: _menu_grid()})
    notes: list[str] = []
    errors: list[str] = []
    assert (
        _restore_hidden_manual_rows(gateway, "last-id", live=True, notes=notes, errors=errors)
        == 0
    )
    assert notes == []
    assert errors == []


def test_live_sync_reveals_hidden_manual_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MENU_GROUP_SIMILAR", "false")
    gateway = _book(hidden=[11])
    result = run_menu_sync(
        make_settings(google_spreadsheet_id="last-id"),
        live=True,
        gateway=gateway,
        shop_client=EmptyShop(),
    )
    assert result.status == "ok"
    assert gateway.hide_requests and gateway.hide_requests[-1][2] is False
    assert 11 in gateway.hide_requests[-1][1]
    assert gateway.hidden == []
    assert any("dòng nhập tay" in note for note in result.notes)
    assert gateway.values[TAB_MENU][10][1] == SLOT


def test_preflight_warns_when_hidden_row_is_manual_product() -> None:
    notes: list[str] = []
    _check_hidden_rows(_book(hidden=[7, 11]), make_settings(), notes)
    warning = next(note for note in notes if "CẢNH BÁO" in note)
    assert "đang ẩn 2 dòng (7, 11)" in warning
    assert "trong đó 11 là sản phẩm nhập tay NASTELEID" in warning


def test_preflight_keeps_api_hidden_rows_as_note_only() -> None:
    notes: list[str] = []
    _check_hidden_rows(_book(hidden=[7]), make_settings(), notes)
    assert not any("CẢNH BÁO" in note for note in notes)
    assert any("đang ẩn 1 dòng API (7)" in note for note in notes)


def test_preflight_notes_menu_without_hidden_rows() -> None:
    clear: list[str] = []
    _check_hidden_rows(_book(hidden=[]), make_settings(), clear)
    assert any("không có dòng nào bị ẩn" in note for note in clear)

