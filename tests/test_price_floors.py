from __future__ import annotations

import json

import pytest

from shop_integration.combined_quote import shop_quote_rows
from shop_integration.menu_preflight import _check_price_floors
from shop_integration.menu_sync import _price_floor_notes
from shop_integration.models import Product, Variant
from shop_integration.price_floors import (
    PriceFloorError,
    PriceFloorRule,
    PriceFloorStore,
    load_price_floors,
)
from shop_integration.pricing import quote_cost, round_pretty_vnd


def _product(
    *,
    product_id: str = "local_55",
    title: str = "Meitu SVip, VIP+ 7 days riêng tư - BHF",
    cost: int = 9500,
) -> Product:
    return Product(
        id=product_id,
        title=title,
        variants=[
            Variant(
                id=product_id,
                price_vnd=cost,
                in_stock=False,
                in_stock_presence="value",
                title=title,
                available_quantity=0,
                quantity_presence="value",
            )
        ],
    )


def _store(tmp_path, *items: dict) -> PriceFloorStore:
    target = tmp_path / "price_floors.json"
    target.write_text(
        json.dumps({"version": 1, "items": list(items)}),
        encoding="utf-8",
    )
    return load_price_floors(target)


def test_meitu_and_wink_hit_the_floor_and_other_skus_do_not() -> None:
    floors = load_price_floors()
    products = [
        _product(),
        _product(product_id="local_56", title="Wink VIP+ riêng tư 7 Days", cost=9600),
        _product(product_id="local_cg", title="ChatGPT — Plus", cost=9500),
    ]
    rows = shop_quote_rows(products, floors=floors)
    by_id = {row["ProductID"]: row for row in rows}
    assert by_id["local_55"]["PRICE"] == 24000
    assert by_id["local_56"]["PRICE"] == 24000
    assert by_id["local_cg"]["PRICE"] == round_pretty_vnd(quote_cost(9500).selling or 0) == 13000


def test_engine_price_above_the_floor_wins_without_a_cap() -> None:
    floors = load_price_floors()
    rows = shop_quote_rows([_product(cost=20000)], floors=floors)
    assert rows[0]["PRICE"] == round_pretty_vnd(quote_cost(20000).selling or 0) == 26000
    assert rows[0]["PRICE"] > 25000


def test_cost_fluctuation_never_drops_below_the_floor() -> None:
    floors = load_price_floors()
    for cost in (1000, 5000, 9500, 9600, 9800, 10000, 18000):
        row = shop_quote_rows([_product(cost=cost)], floors=floors)[0]
        assert row["PRICE"] == 24000, cost


def test_the_floor_is_not_added_twice() -> None:
    floors = load_price_floors()
    row = shop_quote_rows([_product(cost=9500)], floors=floors)[0]
    quote = quote_cost(9500)
    assert row["PRICE"] == 24000
    assert row["PRICE"] != 24000 + (quote.profit or 0)
    assert row["PRICE"] >= quote.selling or 0


def test_other_products_and_other_packages_stay_unchanged(tmp_path) -> None:
    floors = _store(
        tmp_path,
        {
            "label": "Meitu VIP",
            "product_ids": ["local_55"],
            "name_patterns": ["(?i)^\\s*meitu\\b"],
            "min_price": 24000,
        },
    )
    same_name_other_id = _product(product_id="local_99")
    other_name_same_id = _product(product_id="local_55", title="Canva Pro 1 năm")
    other_sku = _product(product_id="local_77", title="CapCut Pro", cost=9500)
    rows = shop_quote_rows(
        [same_name_other_id, other_name_same_id, other_sku],
        floors=floors,
    )
    assert [row["PRICE"] for row in rows] == [13000, 13000, 13000]


def test_store_without_rules_returns_the_engine_price() -> None:
    row = shop_quote_rows([_product()], floors=PriceFloorStore())[0]
    assert row["PRICE"] == 13000


def test_rule_matches_by_id_even_when_the_supplier_renames_the_sku() -> None:
    store = PriceFloorStore(
        rules=(PriceFloorRule(label="Meitu VIP", min_price=24000, product_ids=("local_55",)),)
    )
    row = shop_quote_rows([_product(title="MT VIP 7 ngày")], floors=store)[0]
    assert row["PRICE"] == 24000


def test_missing_file_does_not_invent_a_floor(tmp_path) -> None:
    store = load_price_floors(tmp_path / "missing.json")
    assert store.rules == ()
    assert store.apply(13000, "local_55", ("Meitu SVip",)) == 13000


def test_environment_variable_points_to_another_file(tmp_path, monkeypatch) -> None:
    target = tmp_path / "another.json"
    target.write_text(
        json.dumps(
            {
                "version": 1,
                "items": [{"label": "X", "product_ids": ["local_x"], "min_price": 50000}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PRICE_FLOORS_FILE", str(target))
    store = load_price_floors()
    assert store.path == str(target.resolve())
    assert store.apply(13000, "local_x") == 50000


def test_corrupt_file_stops_before_a_write(tmp_path) -> None:
    target = tmp_path / "price_floors.json"
    target.write_text("{", encoding="utf-8")
    with pytest.raises(PriceFloorError):
        load_price_floors(target)


@pytest.mark.parametrize(
    "item",
    [
        {"label": "Thiếu giá", "product_ids": ["local_55"]},
        {"label": "Giá âm", "product_ids": ["local_55"], "min_price": -1},
        {"label": "Giá thập phân", "product_ids": ["local_55"], "min_price": 24000.5},
        {"label": "Không nhận diện", "min_price": 24000},
        {"label": "Sai regex", "name_patterns": ["("], "min_price": 24000},
        {"label": "Trường lạ", "product_ids": ["local_55"], "min_price": 24000, "price": 1},
        {"label": "", "product_ids": ["local_55"], "min_price": 24000},
    ],
)
def test_invalid_rules_are_rejected(tmp_path, item) -> None:
    target = tmp_path / "price_floors.json"
    target.write_text(
        json.dumps({"version": 1, "items": [item]}),
        encoding="utf-8",
    )
    with pytest.raises(PriceFloorError):
        load_price_floors(target)


def test_unknown_version_is_rejected(tmp_path) -> None:
    target = tmp_path / "price_floors.json"
    target.write_text(json.dumps({"version": 2, "items": []}), encoding="utf-8")
    with pytest.raises(PriceFloorError):
        load_price_floors(target)


def test_sync_notes_say_which_rules_matched_the_source() -> None:
    notes = _price_floor_notes(
        [
            _product(),
            _product(product_id="local_56", title="Wink VIP+ riêng tư 7 Days", cost=9600),
        ]
    )
    assert notes == ["Giá sàn: 2 quy tắc khớp SKU nguồn."]
    missing = _price_floor_notes([_product(product_id="local_55")])
    assert "Wink VIP" in missing[0]
    assert "Meitu VIP" not in missing[0]


def test_preflight_reports_the_floor_rules() -> None:
    blockers: list[str] = []
    notes: list[str] = []
    _check_price_floors(blockers, notes)
    assert blockers == []
    assert notes and "Meitu VIP=24000" in notes[0]
    assert "Wink VIP=24000" in notes[0]


def test_preflight_blocks_a_corrupt_floor_file(tmp_path, monkeypatch) -> None:
    target = tmp_path / "price_floors.json"
    target.write_text("{", encoding="utf-8")
    monkeypatch.setenv("PRICE_FLOORS_FILE", str(target))
    blockers: list[str] = []
    notes: list[str] = []
    _check_price_floors(blockers, notes)
    assert blockers
    assert notes == []

