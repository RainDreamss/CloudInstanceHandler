# tests/common/test_statistic_metric_data.py
"""纯逻辑层：statistic_metric_data 聚合契约（固化自 Temp/validate_unify_step1.py §4）。"""
import pytest
import pandas as pd

from cloudinstancehandler.common.BasicDataFrame import BasicDataFrame


class _Holder(BasicDataFrame):
    pass


@pytest.fixture
def holder():
    return _Holder()


@pytest.fixture
def df():
    return pd.DataFrame({
        "id": ["a", "a", "b", "b"],
        "timestamp": [1, 2, 1, 2],
        "max": [10.0, 20.0, 30.0, 40.0],
        "unit": ["bit/s"] * 4,
    })


def test_none_approach_raises(holder, df):
    with pytest.raises(ValueError):
        holder.statistic_metric_data(field_name="max", df_data=df)


def test_max_grouped(holder, df):
    r = holder.statistic_metric_data(field_name="max", statistics_approach=["max"],
                                     df_data=df, group_by="id")
    assert sorted(r.columns) == ["id", "max_max"]
    assert r.set_index("id")["max_max"].to_dict() == {"a": 20.0, "b": 40.0}


def test_group_by_auto(holder, df):
    r = holder.statistic_metric_data(field_name="max", statistics_approach=["last"],
                                     df_data=df.sort_values("timestamp"), group_by="auto")
    assert {"id", "unit", "max_last"} <= set(r.columns)


def test_all_expands(holder, df):
    r = holder.statistic_metric_data(field_name="max", statistics_approach=["all"],
                                     df_data=df, group_by="id")
    assert {"max_last", "max_max", "max_min", "max_avg", "max_max_95", "max_sum"} <= set(r.columns)


def test_invalid_method_raises(holder, df):
    with pytest.raises(ValueError):
        holder.statistic_metric_data(field_name="max", statistics_approach=["median"],
                                     df_data=df, group_by="id")


def test_no_group_single_row(holder, df):
    r = holder.statistic_metric_data(field_name="max", statistics_approach=["max"], df_data=df)
    assert r.shape[0] == 1
    assert "max_max" in r.columns
