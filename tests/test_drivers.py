"""驱动相关的纯函数测试（不需要真机）。"""

from __future__ import annotations

from at.drivers.u2 import id_selector_args


def test_short_id_uses_regex_match() -> None:
    args = id_selector_args("btn_login")
    assert args == {"resourceIdMatches": ".*:id/btn_login$"}


def test_full_id_used_as_is() -> None:
    args = id_selector_args("com.liguan.xingjuyun:id/btn_login")
    assert args == {"resourceId": "com.liguan.xingjuyun:id/btn_login"}


def test_id_with_special_chars_is_escaped() -> None:
    args = id_selector_args("a.b-c")
    assert args["resourceIdMatches"] == r".*:id/a\.b\-c$"
