"""Giá sàn bán lẻ theo SKU. Chỉ nâng giá, không hạ giá.

Giá bán cuối cùng = MAX(giá sàn, giá bán đã tính từ pricing engine). Giá của
pricing engine đã gồm lợi nhuận và đã làm tròn đẹp, nên quy tắc này không cộng
lợi nhuận lần hai và không bao giờ bán dưới giá engine.

Cấu hình nằm ở ``data/price_floors.json`` và được đọc lại mỗi lượt dựng báo giá,
nên lượt đồng bộ API sau không ghi đè quy tắc. Mỗi mục khớp SKU khi thoả tất cả
điều kiện đã khai báo: ``product_ids`` (nếu có) và ``name_patterns`` (nếu có).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from shop_integration.config import PROJECT_ROOT
from shop_integration.errors import IntegrationError

FLOOR_VERSION = 1
DEFAULT_RELATIVE_PATH = Path("data") / "price_floors.json"
ENV_PATH = "PRICE_FLOORS_FILE"
_ITEM_FIELDS = frozenset({"label", "product_ids", "name_patterns", "min_price"})


class PriceFloorError(IntegrationError):
    """File giá sàn hỏng hoặc chứa giá trị không hợp lệ."""


@dataclass(frozen=True)
class PriceFloorRule:
    """Một SKU (hoặc nhóm SKU) có giá sàn bán lẻ."""

    label: str
    min_price: int
    product_ids: tuple[str, ...] = ()
    name_patterns: tuple[re.Pattern[str], ...] = ()

    def matches(self, product_id: object, names: Iterable[object]) -> bool:
        """Khớp khi đúng product ID đã khai báo và đúng mẫu tên đã khai báo."""

        if self.product_ids and _text(product_id) not in self.product_ids:
            return False
        if not self.name_patterns:
            return bool(self.product_ids)
        for name in names:
            text = _text(name)
            if not text:
                continue
            if any(pattern.search(text) for pattern in self.name_patterns):
                return True
        return False


@dataclass
class PriceFloorStore:
    """Tập quy tắc giá sàn đã đọc từ file."""

    rules: tuple[PriceFloorRule, ...] = ()
    path: str = ""

    def floor_for(self, product_id: object, names: Iterable[object] = ()) -> int | None:
        """Giá sàn cao nhất áp cho SKU. ``None`` khi SKU không thuộc quy tắc nào."""

        found = [rule.min_price for rule in self.rules if rule.matches(product_id, names)]
        return max(found) if found else None

    def apply(
        self,
        price: int | None,
        product_id: object,
        names: Iterable[object] = (),
    ) -> int | None:
        """Giá cuối cùng = MAX(giá sàn, giá engine). Không hạ giá, không cộng thêm."""

        if price is None:
            return None
        floor = self.floor_for(product_id, names)
        if floor is None:
            return price
        return max(int(price), floor)

    def matched_labels(self, product_id: object, names: Iterable[object] = ()) -> set[str]:
        used = tuple(names)
        return {rule.label for rule in self.rules if rule.matches(product_id, used)}


def default_price_floor_path() -> Path:
    raw = os.environ.get(ENV_PATH, "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            return (PROJECT_ROOT / candidate).resolve()
        return candidate.resolve()
    return (PROJECT_ROOT / DEFAULT_RELATIVE_PATH).resolve()


def load_price_floors(path: Path | None = None) -> PriceFloorStore:
    """Đọc file mỗi lần gọi. File chưa có thì không áp giá sàn nào."""

    target = (path or default_price_floor_path()).resolve()
    if not target.exists():
        return PriceFloorStore(path=str(target))
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PriceFloorError(f"Không đọc được giá sàn '{target.name}': {exc}") from exc
    if not isinstance(payload, dict):
        raise PriceFloorError("Giá sàn phải là một object JSON.")
    version = payload.get("version")
    if version != FLOOR_VERSION:
        raise PriceFloorError(f"Giá sàn version '{version}' không được hỗ trợ.")
    raw_items = payload.get("items", [])
    if not isinstance(raw_items, list):
        raise PriceFloorError("Giá sàn items phải là danh sách.")
    rules: list[PriceFloorRule] = []
    labels: set[str] = set()
    for index, raw in enumerate(raw_items, start=1):
        rules.append(_parse_rule(raw, index, labels))
    return PriceFloorStore(rules=tuple(rules), path=str(target))


def _parse_rule(raw: object, index: int, labels: set[str]) -> PriceFloorRule:
    if not isinstance(raw, dict):
        raise PriceFloorError(f"Mục giá sàn thứ {index} không phải object.")
    unknown = set(raw) - _ITEM_FIELDS
    if unknown:
        raise PriceFloorError(
            "Giá sàn chứa trường không được phép: " + ", ".join(sorted(unknown))
        )
    label = _text(raw.get("label"))
    if not label:
        raise PriceFloorError(f"Mục giá sàn thứ {index} thiếu label.")
    if label in labels:
        raise PriceFloorError(f"Giá sàn trùng label '{label}'.")
    labels.add(label)
    min_price = raw.get("min_price")
    if isinstance(min_price, bool) or not isinstance(min_price, int) or min_price <= 0:
        raise PriceFloorError(f"Giá sàn '{label}' phải là số nguyên VND lớn hơn 0.")
    product_ids = _text_list(raw.get("product_ids"), label, "product_ids")
    patterns = _compile_patterns(raw.get("name_patterns"), label)
    if not product_ids and not patterns:
        raise PriceFloorError(
            f"Giá sàn '{label}' cần product_ids hoặc name_patterns để nhận diện SKU."
        )
    return PriceFloorRule(
        label=label,
        min_price=min_price,
        product_ids=product_ids,
        name_patterns=patterns,
    )


def _text_list(value: object, label: str, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PriceFloorError(f"Giá sàn '{label}': {field_name} phải là danh sách.")
    items = tuple(_text(item) for item in value)
    if any(not item for item in items):
        raise PriceFloorError(f"Giá sàn '{label}': {field_name} có mục rỗng.")
    if len(set(items)) != len(items):
        raise PriceFloorError(f"Giá sàn '{label}': {field_name} bị trùng.")
    return items


def _compile_patterns(value: object, label: str) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    for pattern in _text_list(value, label, "name_patterns"):
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            raise PriceFloorError(
                f"Giá sàn '{label}': name_patterns '{pattern}' không hợp lệ ({exc})."
            ) from exc
    return tuple(compiled)


def _text(value: object) -> str:
    return str(value or "").strip()
