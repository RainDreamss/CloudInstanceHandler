# tests/aliyun/test_aliyun_instance.py
"""阿里云基类指标查询 mock 层测试（Tea CMS 迁移后的行为等价性锁定，零网络、假凭证）。

覆盖：批次切分与 dimensions JSON 串、dimensions_df 优先、原始/统计双路径、
field_name 回退、DescribeMetricLast NextToken 循环与 Success str 兼容、
native express 默认串（保留老实现写法）、namespace 校验、空数据路径。
"""
import json
import asyncio

import pytest
import pandas as pd

from cloudinstancehandler.aliyun.AliyunInstance import AliyunInstance
from cloudinstancehandler.common.funcs import get_time_range

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class _Probe(AliyunInstance):
    def __init__(self):
        super().__init__(FAKE_AK, FAKE_SK)
        self.namespace = "acs_test_dashboard"


class FakeBody:
    def __init__(self, datapoints=None, success=True, next_token=None, code="200"):
        self.datapoints = datapoints
        self.success = success
        self.next_token = next_token
        self.code = code

    def to_map(self):
        return {"Datapoints": self.datapoints, "Success": self.success,
                "NextToken": self.next_token, "Code": self.code}


class FakeResp:
    def __init__(self, body):
        self.body = body


def make_fake_client(list_points_fn=None, last_pages=None, data_points_fn=None):
    state = {"list_requests": [], "last_requests": [], "data_requests": []}

    class FakeCmsClient:
        def describe_metric_list_with_options(self, request, runtime):
            dims = json.loads(request.dimensions)
            state["list_requests"].append({
                "dimensions": dims, "namespace": request.namespace,
                "metric_name": request.metric_name, "period": request.period,
                "start_time": request.start_time, "end_time": request.end_time,
            })
            points = (list_points_fn(dims) if list_points_fn else
                      [{"instanceId": d["instanceId"], "Timestamp": 1700000000000,
                        "Maximum": 10.0} for d in dims])
            return FakeResp(FakeBody(datapoints=json.dumps(points)))

        def describe_metric_data_with_options(self, request, runtime):
            dims = json.loads(request.dimensions)
            state["data_requests"].append({
                "dimensions": dims, "express": request.express,
                "namespace": request.namespace, "metric_name": request.metric_name,
            })
            points = (data_points_fn(dims) if data_points_fn else
                      [{"instanceId": d["instanceId"], "timestamp": 1700000000000,
                        "Maximum": 10.0} for d in dims])
            return FakeResp(FakeBody(datapoints=json.dumps(points)))

        def describe_metric_last_with_options(self, request, runtime):
            token = getattr(request, "next_token", None)
            state["last_requests"].append({"next_token": token, "length": request.length,
                                           "express": request.express})
            return FakeResp(last_pages[token])

    return FakeCmsClient(), state


def patch_client(monkeypatch, obj, fake):
    monkeypatch.setattr(obj, "_create_cms_client", lambda region_id: fake)


def test_batch_split_and_raw_return(monkeypatch):
    probe = _Probe()
    fake, state = make_fake_client()
    patch_client(monkeypatch, probe, fake)

    ids = [f"ins-test-{i:03d}" for i in range(120)]
    df = probe.fetch_metric_data(instance_ids=ids, metric_name="CPUUtilization",
                                 time_range=get_time_range(start_offset_minutes=10),
                                 page_size=50)
    assert [len(r["dimensions"]) for r in state["list_requests"]] == [50, 50, 20]
    assert state["list_requests"][0]["namespace"] == "acs_test_dashboard"
    assert state["list_requests"][0]["period"] == "300"
    assert len(df) == 120  # statistics_approach=None → 原始点
    assert probe.metric_data is df


def test_dimensions_df_precedence(monkeypatch):
    probe = _Probe()
    fake, state = make_fake_client()
    patch_client(monkeypatch, probe, fake)

    dims_df = pd.DataFrame([{"instanceId": "ins-test-a", "device": "disk0"}])
    probe.fetch_metric_data(instance_ids=["ins-test-ignored"], metric_name="CPUUtilization",
                            time_range=get_time_range(start_offset_minutes=10),
                            dimensions_df=dims_df)
    assert state["list_requests"][0]["dimensions"] == [{"instanceId": "ins-test-a", "device": "disk0"}]


def test_statistics_path_and_field_fallback(monkeypatch):
    def points_fn(dims):
        values = {"ins-test-a": [10.0, 20.0], "ins-test-b": [30.0, 40.0]}
        return [{"instanceId": d["instanceId"], "Timestamp": 1700000000000 + i * 60000,
                 "Maximum": v} for d in dims for i, v in enumerate(values[d["instanceId"]])]

    probe = _Probe()
    fake, _ = make_fake_client(list_points_fn=points_fn)
    patch_client(monkeypatch, probe, fake)
    df = probe.fetch_metric_data(instance_ids=["ins-test-a", "ins-test-b"],
                                 metric_name="CPUUtilization",
                                 time_range=get_time_range(start_offset_minutes=10),
                                 statistics_approach=["max"])
    assert "CPUUtilization_max" in df.columns
    by_id = df.set_index("instanceId")["CPUUtilization_max"]
    assert by_id["ins-test-a"] == 20.0 and by_id["ins-test-b"] == 40.0

    # field_name 回退：数据只有 Average 列时自动匹配
    def avg_points(dims):
        return [{"instanceId": d["instanceId"], "Timestamp": 1700000000000, "Average": 5.0}
                for d in dims]
    probe2 = _Probe()
    fake2, _ = make_fake_client(list_points_fn=avg_points)
    patch_client(monkeypatch, probe2, fake2)
    df2 = probe2.fetch_metric_data(instance_ids=["ins-test-a"], metric_name="CPUUtilization",
                                   time_range=get_time_range(start_offset_minutes=10),
                                   statistics_approach=["avg"])
    assert df2.iloc[0]["CPUUtilization_avg"] == 5.0


def test_last_next_token_loop_and_success_str_compat(monkeypatch):
    pages = {
        None: FakeBody(datapoints=json.dumps([
            {"instanceId": "ins-test-a", "timestamp": 1700000000000, "Maximum": 1.0}]),
            success=True, next_token="token-test-2"),  # bool 形态
        "token-test-2": FakeBody(datapoints=json.dumps([
            {"instanceId": "ins-test-b", "timestamp": 1700000000000, "Maximum": 2.0}]),
            success="true", next_token=None),  # str 形态（Tea from_map 不转型）
    }
    probe = _Probe()
    fake, state = make_fake_client(last_pages=pages)
    patch_client(monkeypatch, probe, fake)

    df = probe.get_metric_last_next_token(region_id="cn-test", metric_name="CPUUtilization",
                                          time_range=get_time_range(start_offset_minutes=10),
                                          instance_ids=["ins-test-a", "ins-test-b"])
    assert len(df) == 2
    assert state["last_requests"][0]["length"] == "1000"
    assert state["last_requests"][1]["next_token"] == "token-test-2"
    assert "CPUUtilization_Maximum" in df.columns  # 列前缀改名
    assert "instanceId" in df.columns  # 白名单列不加前缀


def test_last_failure_returns_empty(monkeypatch):
    pages = {None: FakeBody(datapoints="[]", success=False)}
    probe = _Probe()
    fake, _ = make_fake_client(last_pages=pages)
    patch_client(monkeypatch, probe, fake)
    df = probe.get_metric_last_next_token(region_id="cn-test", metric_name="CPUUtilization",
                                          time_range=get_time_range(start_offset_minutes=10),
                                          instance_ids=["ins-test-a"])
    assert df.empty


def test_native_express_default_preserved(monkeypatch):
    probe = _Probe()
    fake, state = make_fake_client()
    patch_client(monkeypatch, probe, fake)
    probe.fetch_metric_data_native(instance_ids=["ins-test-a"], metric_name="CPUUtilization",
                                   time_range=get_time_range(start_offset_minutes=10))
    # 老实现默认 express 写法原样保留（dimension_name 不带引号的怪癖）
    assert state["data_requests"][0]["express"] == '{"groupby":[instanceId,"timestamp"]}'


def test_namespace_required_and_empty_datapoints(monkeypatch):
    bare = AliyunInstance(FAKE_AK, FAKE_SK)  # namespace 未设置
    with pytest.raises(ValueError):
        bare.fetch_metric_data(instance_ids=["ins-test-a"], metric_name="CPUUtilization",
                               time_range=get_time_range(start_offset_minutes=10))

    probe = _Probe()
    fake, _ = make_fake_client(list_points_fn=lambda dims: [])
    patch_client(monkeypatch, probe, fake)
    df = probe.fetch_metric_data(instance_ids=["ins-test-a"], metric_name="CPUUtilization",
                                 time_range=get_time_range(start_offset_minutes=10))
    assert df.empty
