# tests/volcengine/test_volc_instance.py
"""火山云基类指标查询 mock 层测试（零网络、假凭证）。

覆盖：dimensions_df 多维度构造（对齐华为/阿里语义）、单维度 instance_ids 路径、
批次切分、双 None 校验、多维度显式 group_by 统计。
"""
import asyncio

import pytest
import pandas as pd

import volcenginesdkvolcobserve
from volcenginesdkcore.rest import ApiException
from cloudinstancehandler.volcengine.VolcInstance import VolcInstance
from cloudinstancehandler.common.funcs import get_time_range
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDServerError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class _Probe(VolcInstance):
    def __init__(self):
        super().__init__(FAKE_AK, FAKE_SK)
        self.namespace = "volc_test"
        self.sub_namespace = "volc_test_sub"  # SDK 模型校验 sub_namespace 非 None


class FakeDictResp:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self):
        return self._payload


def make_fake_api(state, error=None, fail_on_value=None):
    class FakeApi:
        def __init__(self, client):
            pass

        def get_metric_data(self, request):
            state["requests"].append(request)
            if error is not None:
                values = {d.value for inst in request.instances for d in inst.dimensions}
                if fail_on_value is None or fail_on_value in values:
                    raise error
            results = []
            for inst in request.instances:
                dims = [{"name": d.name, "value": d.value} for d in inst.dimensions]
                results.append({
                    "data_points": [{"timestamp": 1700000000, "value": 10.0}],
                    "dimensions": dims,
                })
            return FakeDictResp({"data": {"metric_data_results": results}})

    return FakeApi


def patch_api(monkeypatch, state):
    monkeypatch.setattr(volcenginesdkvolcobserve, "VOLCOBSERVEApi", make_fake_api(state))


def test_multi_dimensions_df(monkeypatch):
    state = {"requests": []}
    patch_api(monkeypatch, state)
    probe = _Probe()

    dims_df = pd.DataFrame([
        {"instanceId": "ins-test-a", "device": "disk0"},
        {"instanceId": "ins-test-b", "device": "disk1"},
    ])
    df = asyncio.run(probe.fetch_metric_data(
        instance_ids=None, metric_name="disk_usage",
        time_range=get_time_range(start_offset_minutes=10),
        dimensions_df=dims_df))

    assert len(state["requests"]) == 1
    instances = state["requests"][0].instances
    assert len(instances) == 2
    first_dims = {d.name: d.value for d in instances[0].dimensions}
    assert first_dims == {"instanceId": "ins-test-a", "device": "disk0"}  # 每行一个维度组合
    assert {"instanceId", "device", "value"} <= set(df.columns)  # 响应维度列展开
    assert len(df) == 2


def test_single_dimension_ids_path(monkeypatch):
    state = {"requests": []}
    patch_api(monkeypatch, state)
    probe = _Probe()

    asyncio.run(probe.fetch_metric_data(
        instance_ids=["res-test-001"], metric_name="cpu",
        time_range=get_time_range(start_offset_minutes=10)))
    dims = state["requests"][0].instances[0].dimensions
    assert len(dims) == 1
    assert dims[0].name == "ResourceID" and dims[0].value == "res-test-001"


def test_batching(monkeypatch):
    state = {"requests": []}
    patch_api(monkeypatch, state)
    probe = _Probe()

    asyncio.run(probe.fetch_metric_data(
        instance_ids=["res-test-001", "res-test-002", "res-test-003"],
        metric_name="cpu", time_range=get_time_range(start_offset_minutes=10),
        page_size=2))
    assert [len(r.instances) for r in state["requests"]] == [2, 1]


def test_both_none_raises(monkeypatch):
    state = {"requests": []}
    patch_api(monkeypatch, state)
    probe = _Probe()
    with pytest.raises(ValueError):
        asyncio.run(probe.fetch_metric_data(
            instance_ids=None, metric_name="cpu",
            time_range=get_time_range(start_offset_minutes=10)))


def test_multi_dim_statistics_explicit_group_by(monkeypatch):
    state = {"requests": []}
    patch_api(monkeypatch, state)
    probe = _Probe()

    dims_df = pd.DataFrame([
        {"instanceId": "ins-test-a", "device": "disk0"},
        {"instanceId": "ins-test-a", "device": "disk1"},
    ])
    df = asyncio.run(probe.fetch_metric_data(
        instance_ids=None, metric_name="disk_usage",
        time_range=get_time_range(start_offset_minutes=10),
        dimensions_df=dims_df, statistics_approach=["max"], group_by="instanceId"))
    assert "disk_usage_max" in df.columns
    assert df.iloc[0]["disk_usage_max"] == 10.0


def test_batch_400_raises_parameter_error_through_gather(monkeypatch):
    """并发批次中任一任务 400：非 strict 也经 gather 穿透上抛 CIDParameterError"""
    state = {"requests": []}
    monkeypatch.setattr(
        volcenginesdkvolcobserve, "VOLCOBSERVEApi",
        make_fake_api(state, error=ApiException(status=400, reason="Bad Request")))
    probe = _Probe()
    with pytest.raises(CIDParameterError):
        asyncio.run(probe.fetch_metric_data(
            instance_ids=["res-test-001", "res-test-002"], metric_name="cpu",
            time_range=get_time_range(start_offset_minutes=10), page_size=1))


def test_batch_500_tolerated_non_strict_strict_raises(monkeypatch):
    """500 非 strict 容错（失败批次返回空，保留成功批次）；strict=True 抛 CIDServerError"""
    state = {"requests": []}
    monkeypatch.setattr(
        volcenginesdkvolcobserve, "VOLCOBSERVEApi",
        make_fake_api(state, error=ApiException(status=500, reason="Internal Error"),
                      fail_on_value="res-test-002"))
    probe = _Probe()
    df = asyncio.run(probe.fetch_metric_data(
        instance_ids=["res-test-001", "res-test-002"], metric_name="cpu",
        time_range=get_time_range(start_offset_minutes=10), page_size=1))
    assert list(df["ResourceID"]) == ["res-test-001"]  # 失败批次容错为空，不抛

    strict_probe = _Probe()
    strict_probe.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(strict_probe.fetch_metric_data(
            instance_ids=["res-test-001", "res-test-002"], metric_name="cpu",
            time_range=get_time_range(start_offset_minutes=10), page_size=1))
