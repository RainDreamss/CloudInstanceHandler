# tests/common/test_deprecated.py
"""纯逻辑层：remap_legacy_kwargs 与废弃别名桩契约
（固化自 Temp/validate_unify_step1.py §3§6§7）。monkeypatch 捕获转发参数，零网络。"""
import asyncio
import warnings

import pytest
import pandas as pd

from cloudinstancehandler.aliyun.AliyunInstance import AliyunInstance
from cloudinstancehandler.hwyun.HwyunInstance import HwyunInstance
from cloudinstancehandler.tencentcloud.TencentCloudInstance import TencentCloudInstance
from cloudinstancehandler.volcengine.VolcInstance import VolcInstance
from cloudinstancehandler.common.deprecated import remap_legacy_kwargs


def test_remap_mapping_and_defaults():
    out = remap_legacy_kwargs({"TimeDict": 1, "instance_list": 2},
                              {"TimeDict": "time_range", "instance_list": "instance_ids"},
                              defaults={"statistics_approach": ["max"]})
    assert out == {"time_range": 1, "instance_ids": 2, "statistics_approach": ["max"]}


def test_remap_no_override_explicit():
    out = remap_legacy_kwargs({"time_range": 9, "statistics_approach": ["last"]},
                              {"TimeDict": "time_range"},
                              defaults={"statistics_approach": ["max"]})
    assert out == {"time_range": 9, "statistics_approach": ["last"]}


def test_remap_conflict_raises():
    with pytest.raises(ValueError):
        remap_legacy_kwargs({"TimeDict": 1, "time_range": 2}, {"TimeDict": "time_range"})


def _capture(monkeypatch, obj, name, async_mode=False):
    captured = {}
    if async_mode:
        async def cap(*args, **kwargs):
            captured.update(kwargs)
            return pd.DataFrame()
    else:
        def cap(*args, **kwargs):
            captured.update(kwargs)
            return pd.DataFrame()
    monkeypatch.setattr(obj, name, cap)
    return captured


def _warns_deprecation(fn):
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        fn()
    assert any(issubclass(x.category, DeprecationWarning) for x in w), \
        str([str(x.message) for x in w])


def test_aliyun_get_metric_list_stub(monkeypatch):
    a = AliyunInstance("ak", "sk")
    a.namespace = "acs_test"
    captured = _capture(monkeypatch, a, "fetch_metric_data")
    _warns_deprecation(lambda: a.get_metric_list(metric_name="m", TimeDict={"t": 1},
                                                 instance_list=["i-1"]))
    assert captured["time_range"] == {"t": 1}
    assert captured["instance_ids"] == ["i-1"]
    assert captured["statistics_approach"] == ["max"]  # 老签名默认统计行为


def test_aliyun_get_metric_data_stub_to_native(monkeypatch):
    a = AliyunInstance("ak", "sk")
    a.namespace = "acs_test"
    captured = _capture(monkeypatch, a, "fetch_metric_data_native")
    _warns_deprecation(lambda: a.get_metric_data(instance_list=["i-2"], metric_name="m",
                                                 TimeDict={"t": 2}))
    assert captured["instance_ids"] == ["i-2"]
    assert captured["time_range"] == {"t": 2}


def test_hwyun_stub_filter_and_auto(monkeypatch):
    hw = HwyunInstance("ak", "sk")
    hw.namespace = "SYS.TEST"
    captured = _capture(monkeypatch, hw, "fetch_metric_data")
    _warns_deprecation(lambda: hw.get_metric_data(region_id="cn-north-4", instance_list=["g-1"],
                                                  metric_name="m", TimeDict={"t": 3}, filter="max"))
    assert captured["native_filter"] == "max"
    assert captured["group_by"] == "auto"  # 华为老默认
    assert captured["instance_ids"] == ["g-1"]


def test_hwyun_stub_dimensions_list_to_df(monkeypatch):
    hw = HwyunInstance("ak", "sk")
    hw.namespace = "SYS.TEST"
    captured = _capture(monkeypatch, hw, "fetch_metric_data")
    _warns_deprecation(lambda: hw.get_metric_data(
        region_id="cn-north-4", instance_list=["g-1"], metric_name="m", TimeDict={"t": 3},
        Dimensions=[[{"name": "id", "value": "g-1"}, {"name": "device", "value": "disk0"}]]))
    dims = captured["dimensions_df"]
    assert isinstance(dims, pd.DataFrame)
    assert dims.iloc[0].get("device") == "disk0"


def test_tencent_stub_default_max(monkeypatch):
    tx = TencentCloudInstance("ak", "sk")
    tx.namespace = "QCE"
    captured = _capture(monkeypatch, tx, "fetch_metric_data")
    _warns_deprecation(lambda: tx.get_metric_data(instance_list=["bwp-1"], metric_name="m",
                                                  TimeDict={"t": 4}))
    assert captured["statistics_approach"] == ["max"]
    assert captured["time_range"] == {"t": 4}


def test_volc_stub_param_mapping(monkeypatch):
    vc = VolcInstance("ak", "sk")
    vc.namespace = "volc_test"
    captured = _capture(monkeypatch, vc, "fetch_metric_data", async_mode=True)
    _warns_deprecation(lambda: asyncio.run(vc.get_metric_data(
        instance_id_list=["eip-1"], metric_name="m", time_dict={"t": 5},
        period="1m", groupby="ResourceID", display_metric_name="bw_out")))
    assert captured["time_range"] == {"t": 5}
    assert captured["instance_ids"] == ["eip-1"]
    assert captured["group_by"] == "ResourceID"
    assert captured["rename_field_name"] == "bw_out"
    assert captured["statistics_approach"] == ["max"]


def test_volc_raw_translation_warning():
    vc = VolcInstance("ak", "sk")
    vc.namespace = "volc_test"
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        df = asyncio.run(vc.fetch_metric_data(
            instance_ids=[], metric_name="m",
            time_range={"start_timestamp": 0, "end_timestamp": 1},
            statistics_approach=["raw"]))
    assert df.empty
    assert any(issubclass(x.category, DeprecationWarning) and "raw" in str(x.message) for x in w), \
        str([str(x.message) for x in w])
