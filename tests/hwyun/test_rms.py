# tests/hwyun/test_rms.py
"""华为云 RMS mock 层测试：伪造 SDK 响应验证纯逻辑（零网络、假凭证）。

覆盖：概览三层嵌套展开、marker 分页、limit 收敛、互斥参数校验、
summary 自动先拉与类型过滤/去重、400 上抛 / 非 400 容错保留已收集部分。
"""
import pytest
import pandas as pd

from cloudinstancehandler.hwyun.RMS import RMS
from cloudinstancehandler.common.exceptions import CIDParameterError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


SUMMARY_PAYLOAD = [
    {"provider": "vpc", "types": [
        {"type": "vpcs", "regions": [{"region_id": "cn-test-4", "count": 1}]},
    ]},
    {"provider": "ecs", "types": [
        {"type": "cloudservers", "regions": [
            {"region_id": "cn-test-4", "count": 2},
            {"region_id": "cn-test-1", "count": 1},
        ]},
    ]},
]


def make_fake_client(pages=None, summary_error=None, list_error_on_call=None):
    """pages: {(provider, type, marker): payload}；list_error_on_call: 第 N 次 list_resources 抛 403"""
    state = {"list_calls": 0, "requests": []}

    class FakeRmsClient:
        def collect_all_resources_summary(self, request):
            if summary_error:
                raise summary_error
            return FakeJsonResp(SUMMARY_PAYLOAD)

        def list_resources(self, request):
            state["list_calls"] += 1
            state["requests"].append(request)
            if list_error_on_call and state["list_calls"] == list_error_on_call:
                raise ClientRequestException(403, SdkError("req-test", "APIGW.0303", "denied"))
            key = (request.provider, request.type, getattr(request, "marker", None))
            return FakeJsonResp(pages[key])

    return FakeRmsClient(), state


def test_summary_flatten(monkeypatch):
    rms = RMS(FAKE_AK, FAKE_SK)
    client, _ = make_fake_client()
    monkeypatch.setattr(rms, "_create_client", lambda region_id="cn-north-4": client)

    df = rms.fetch_resources_summary()
    assert len(df) == 3  # vpc.vpcs×1 + ecs.cloudservers×2 地域
    assert {"provider", "type", "provider_type", "count", "region_id"} <= set(df.columns)
    assert set(df["provider_type"]) == {"vpc.vpcs", "ecs.cloudservers"}
    assert rms.resources_summary is df  # 覆盖存 resources_summary，不进 instance_info
    assert rms.instance_info.empty


def test_by_type_marker_pagination_and_limit_clamp(monkeypatch):
    pages = {
        ("vpc", "vpcs", None): {"resources": [{"id": "vpc-test-001"}],
                                "page_info": {"next_marker": "marker-test-2"}},
        ("vpc", "vpcs", "marker-test-2"): {"resources": [{"id": "vpc-test-002"}],
                                           "page_info": {}},
    }
    rms = RMS(FAKE_AK, FAKE_SK)
    client, state = make_fake_client(pages=pages)
    monkeypatch.setattr(rms, "_create_client", lambda region_id="cn-north-4": client)

    records = rms.fetch_resources_by_type("vpc", "vpcs", limit=500)
    assert [r["id"] for r in records] == ["vpc-test-001", "vpc-test-002"]
    assert state["requests"][0].limit == 200  # 超出上限自动收敛
    assert len(rms.instance_info) == 2  # 自动累积


def test_instance_info_mutually_exclusive():
    rms = RMS(FAKE_AK, FAKE_SK)
    with pytest.raises(ValueError):
        rms.fetch_instance_info(provider_types=["vpc.vpcs"], exclude_provider_types=["ecs.cloudservers"])


def test_instance_info_auto_summary_filter_and_dedup(monkeypatch):
    pages = {
        ("vpc", "vpcs", None): {"resources": [{"id": "vpc-test-001"}], "page_info": {}},
        ("ecs", "cloudservers", None): {"resources": [{"id": "ecs-test-001"}], "page_info": {}},
    }
    rms = RMS(FAKE_AK, FAKE_SK)
    client, state = make_fake_client(pages=pages)
    monkeypatch.setattr(rms, "_create_client", lambda region_id="cn-north-4": client)

    # summary 为空自动先拉；ecs.cloudservers 两个地域条目去重后只拉一次
    records = rms.fetch_instance_info()
    assert len(records) == 2
    assert len(state["requests"]) == 2
    assert len(rms.instance_info) == 2

    # 排除过滤
    rms2 = RMS(FAKE_AK, FAKE_SK)
    client2, state2 = make_fake_client(pages=pages)
    monkeypatch.setattr(rms2, "_create_client", lambda region_id="cn-north-4": client2)
    records2 = rms2.fetch_instance_info(exclude_provider_types=["ecs.cloudservers"])
    assert [r["id"] for r in records2] == ["vpc-test-001"]

    # 包含过滤
    rms3 = RMS(FAKE_AK, FAKE_SK)
    client3, _ = make_fake_client(pages=pages)
    monkeypatch.setattr(rms3, "_create_client", lambda region_id="cn-north-4": client3)
    records3 = rms3.fetch_instance_info(provider_types=["ecs.cloudservers"])
    assert [r["id"] for r in records3] == ["ecs-test-001"]


def test_400_raises(monkeypatch):
    rms = RMS(FAKE_AK, FAKE_SK)
    err = ClientRequestException(400, SdkError("req-test", "RMS.0001", "bad param"))
    client, _ = make_fake_client(summary_error=err)
    monkeypatch.setattr(rms, "_create_client", lambda region_id="cn-north-4": client)
    with pytest.raises(CIDParameterError):  # 统一错误策略：参数级包装为 CID*（__cause__ 保留原异常）
        rms.fetch_resources_summary()


def test_non_400_keeps_partial(monkeypatch):
    pages = {
        ("vpc", "vpcs", None): {"resources": [{"id": "vpc-test-001"}],
                                "page_info": {"next_marker": "marker-test-2"}},
    }
    rms = RMS(FAKE_AK, FAKE_SK)
    client, _ = make_fake_client(pages=pages, list_error_on_call=2)  # 第二页 403
    monkeypatch.setattr(rms, "_create_client", lambda region_id="cn-north-4": client)

    records = rms.fetch_resources_by_type("vpc", "vpcs")
    assert [r["id"] for r in records] == ["vpc-test-001"]  # 容错保留已收集部分
    assert len(rms.instance_info) == 1
