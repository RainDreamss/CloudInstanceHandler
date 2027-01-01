# tests/common/test_period_normalize.py
"""纯逻辑层：火山 period 归一化（固化自 Temp/validate_unify_step1.py §5）。"""
import pytest

from cloudinstancehandler.volcengine.VolcInstance import VolcInstance


@pytest.mark.parametrize("period,expected", [
    ("300", "5m"),
    (60, "1m"),
    ("1m", "1m"),   # 带单位透传
    (3600, "1h"),
    (90, "90s"),
])
def test_normalize_period(period, expected):
    assert VolcInstance._normalize_period(period) == expected
