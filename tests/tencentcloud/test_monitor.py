# tests/tencentcloud/test_monitor.py
"""腾讯云 Monitor mock 层测试：伪造 SDK 响应验证纯逻辑（零网络、假凭证）。

覆盖：策略分页与参数收敛、五种绑定形态分流（IsBindAll / IsDefault / TAG / GROUP / 直绑）、
Dimensions 解析与命名空间映射回退、PARSE_ERROR、NaN 真值安全、规范列前置、
绑定对象 Offset 分页、参数级错误上抛 / 其余容错。
"""
import json
import asyncio

import pytest
import pandas as pd

from cloudinstancehandler.tencentcloud.Monitor import Monitor
from cloudinstancehandler.common.exceptions import CIDError, CIDParameterError
from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_string(self):
        return json.dumps(self._payload)


def policy(pid, namespace="QCE.CVM", **extra):
    base = {"PolicyId": pid, "PolicyName": f"name-{pid}", "Namespace": namespace,
            "Enable": 1, "IsBindAll": 0, "IsDefault": 0, "InstanceGroupId": 0,
            "TagInstances": [], "Region": ["ap-test"]}
    base.update(extra)
    return base


FIVE_FORM_POLICIES = [
    policy("policy-test-001", IsBindAll=1),
    policy("policy-test-002", IsDefault=1),
    policy("policy-test-003", TagInstances=[{"Key": "env", "Value": "test"}]),
    policy("policy-test-004", InstanceGroupId=12345),
    policy("policy-test-005"),  # 直绑，走 DescribeBindingPolicyObjectList
]

BINDING_PAGES = {
    ("policy-test-005", 0): {"Total": 1, "List": [
        {"Dimensions": json.dumps({"unInstanceId": "ins-test001"}), "Region": "ap-test"}]},
}


def make_fake_clients(policies_pages=None, binding_pages=None,
                      policies_error=None, binding_error=None):
    state = {"policy_requests": [], "binding_requests": []}

    class FakeAsyncClient:
        async def DescribeAlarmPolicies(self, req):
            state["policy_requests"].append(req)
            if policies_error:
                raise policies_error
            return FakeJsonResp(policies_pages[req.PageNumber])

    class FakeSyncClient:
        def DescribeBindingPolicyObjectList(self, req):
            state["binding_requests"].append(req)
            if binding_error:
                raise binding_error
            return FakeJsonResp(binding_pages[(req.PolicyId, req.Offset)])

    return FakeAsyncClient(), FakeSyncClient(), state


def patch_clients(monkeypatch, monitor, fake_async, fake_sync):
    monkeypatch.setattr(monitor, "_create_client",
                        lambda use_async=True: fake_async if use_async else fake_sync)


def test_rules_pagination_clamp_and_namespace_wrap(monkeypatch):
    pages = {1: {"TotalCount": 5, "Policies": FIVE_FORM_POLICIES[:2]},
             2: {"TotalCount": 5, "Policies": FIVE_FORM_POLICIES[2:]}}
    monitor = Monitor(FAKE_AK, FAKE_SK)
    fa, fs, state = make_fake_clients(policies_pages=pages)
    patch_clients(monkeypatch, monitor, fa, fs)

    rules = asyncio.run(monitor.fetch_alarm_rules(page_size=500, namespaces="QCE.CVM"))
    assert len(rules) == 5
    assert state["policy_requests"][0].PageSize == 100  # 收敛到上限
    assert state["policy_requests"][0].Module == "monitor"
    assert state["policy_requests"][0].Namespaces == ["QCE.CVM"]  # str 自动包装
    assert [r.PageNumber for r in state["policy_requests"]] == [1, 2]
    assert len(monitor.instance_info) == 5


def test_expand_five_forms(monkeypatch):
    pages = {1: {"TotalCount": 5, "Policies": FIVE_FORM_POLICIES}}
    monitor = Monitor(FAKE_AK, FAKE_SK)
    fa, fs, state = make_fake_clients(policies_pages=pages, binding_pages=BINDING_PAGES)
    patch_clients(monkeypatch, monitor, fa, fs)

    asyncio.run(monitor.fetch_alarm_rules())
    df = monitor.fetch_alarms_associated_resources()

    assert list(df.columns[:3]) == ["alarm_id", "resource_id", "scope"]  # 规范列前置
    by_id = df.set_index("alarm_id")
    assert by_id.loc["policy-test-001", "scope"] == "ALL"      # IsBindAll
    assert by_id.loc["policy-test-002", "scope"] == "ALL"      # IsDefault（2.1.1 修复形态）
    assert by_id.loc["policy-test-003", "scope"] == "TAG"
    assert by_id.loc["policy-test-003", "tag_key"] == "env"
    assert by_id.loc["policy-test-003", "tag_value"] == "test"
    assert by_id.loc["policy-test-004", "scope"] == "GROUP"
    assert by_id.loc["policy-test-004", "instance_group_id"] == 12345
    assert by_id.loc["policy-test-005", "scope"] == "INSTANCE"
    assert by_id.loc["policy-test-005", "resource_id"] == "ins-test001"
    # ALL/TAG/GROUP 形态不调绑定对象接口
    assert [r.PolicyId for r in state["binding_requests"]] == ["policy-test-005"]


def test_dimensions_fallback_and_parse_error(monkeypatch):
    policies = [
        policy("policy-test-006", namespace="QCE.UNKNOWN"),  # 映射缺失 → 首个非空维度值回退
        policy("policy-test-007"),                            # Dimensions 非法 JSON
    ]
    binding = {
        ("policy-test-006", 0): {"Total": 1, "List": [
            {"Dimensions": json.dumps({"foo": "bar-test"}), "Region": "ap-test"}]},
        ("policy-test-007", 0): {"Total": 1, "List": [
            {"Dimensions": "not-json", "Region": "ap-test"}]},
    }
    monitor = Monitor(FAKE_AK, FAKE_SK)
    fa, fs, _ = make_fake_clients(policies_pages={1: {"TotalCount": 2, "Policies": policies}},
                                  binding_pages=binding)
    patch_clients(monkeypatch, monitor, fa, fs)

    asyncio.run(monitor.fetch_alarm_rules())
    df = monitor.fetch_alarms_associated_resources().set_index("alarm_id")
    assert df.loc["policy-test-006", "resource_id"] == "bar-test"
    assert df.loc["policy-test-006", "scope"] == "INSTANCE"
    assert df.loc["policy-test-007", "scope"] == "PARSE_ERROR"
    assert pd.isna(df.loc["policy-test-007", "resource_id"])


def test_binding_offset_pagination(monkeypatch):
    policies = [policy("policy-test-008")]
    binding = {
        ("policy-test-008", 0): {"Total": 3, "List": [
            {"Dimensions": json.dumps({"unInstanceId": "ins-test001"}), "Region": "ap-test"},
            {"Dimensions": json.dumps({"unInstanceId": "ins-test002"}), "Region": "ap-test"}]},
        ("policy-test-008", 2): {"Total": 3, "List": [
            {"Dimensions": json.dumps({"unInstanceId": "ins-test003"}), "Region": "ap-test"}]},
    }
    monitor = Monitor(FAKE_AK, FAKE_SK)
    fa, fs, state = make_fake_clients(policies_pages={1: {"TotalCount": 1, "Policies": policies}},
                                      binding_pages=binding)
    patch_clients(monkeypatch, monitor, fa, fs)

    asyncio.run(monitor.fetch_alarm_rules())
    df = monitor.fetch_alarms_associated_resources(limit=2)
    assert len(df) == 3
    assert [r.Offset for r in state["binding_requests"]] == [0, 2]
    assert state["binding_requests"][0].Limit == 2


def test_nan_flag_safety(monkeypatch):
    """DataFrame  round-trip 后缺失字段为 NaN（NaN 为真值），不得误判为 ALL/GROUP"""
    monitor = Monitor(FAKE_AK, FAKE_SK)
    monitor.instance_info = pd.DataFrame([{
        "PolicyId": "policy-test-009", "Namespace": "QCE.CVM",
        "IsBindAll": float("nan"), "IsDefault": float("nan"),
        "InstanceGroupId": float("nan"), "TagInstances": None,
    }])
    binding = {("policy-test-009", 0): {"Total": 1, "List": [
        {"Dimensions": json.dumps({"unInstanceId": "ins-test001"}), "Region": "ap-test"}]}}
    fa, fs, _ = make_fake_clients(binding_pages=binding)
    patch_clients(monkeypatch, monitor, fa, fs)

    df = monitor.fetch_alarms_associated_resources()
    assert df.iloc[0]["scope"] == "INSTANCE"  # 走直绑分支而非 ALL/GROUP


def test_param_error_raises_other_tolerated(monkeypatch):
    policies = [policy("policy-test-010")]
    monitor = Monitor(FAKE_AK, FAKE_SK)
    fa, fs, _ = make_fake_clients(
        policies_pages={1: {"TotalCount": 1, "Policies": policies}},
        binding_error=TencentCloudSDKException("MissingParameter.GroupId", "缺参", "req-test"))
    patch_clients(monkeypatch, monitor, fa, fs)
    asyncio.run(monitor.fetch_alarm_rules())
    with pytest.raises(CIDParameterError):
        monitor.fetch_alarms_associated_resources()

    monitor2 = Monitor(FAKE_AK, FAKE_SK)
    fa2, fs2, _ = make_fake_clients(
        policies_pages={1: {"TotalCount": 1, "Policies": policies}},
        binding_error=TencentCloudSDKException("InternalError", "内部错误", "req-test"))
    patch_clients(monkeypatch, monitor2, fa2, fs2)
    asyncio.run(monitor2.fetch_alarm_rules())
    assert monitor2.fetch_alarms_associated_resources().empty  # 容错不抛

    # 策略清单侧：参数级上抛 / 其余容错返回已收集部分
    monitor3 = Monitor(FAKE_AK, FAKE_SK)
    fa3, fs3, _ = make_fake_clients(
        policies_error=TencentCloudSDKException("InvalidParameter", "坏参", "req-test"))
    patch_clients(monkeypatch, monitor3, fa3, fs3)
    with pytest.raises(CIDParameterError):
        asyncio.run(monitor3.fetch_alarm_rules())


def test_strict_mode_raises_tolerated_category(monkeypatch):
    """strict=True：原本容错的 InternalError 也上抛（CID* 统一通道）"""
    policies = [policy("policy-test-011")]
    monitor = Monitor(FAKE_AK, FAKE_SK)
    monitor.strict = True
    fa, fs, _ = make_fake_clients(
        policies_pages={1: {"TotalCount": 1, "Policies": policies}},
        binding_error=TencentCloudSDKException("InternalError", "内部错误", "req-test"))
    patch_clients(monkeypatch, monitor, fa, fs)
    asyncio.run(monitor.fetch_alarm_rules())
    with pytest.raises(CIDError) as ei:
        monitor.fetch_alarms_associated_resources()
    assert ei.value.code == "InternalError"
    assert ei.value.original is not None
