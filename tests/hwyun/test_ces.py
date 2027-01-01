# tests/hwyun/test_ces.py
"""华为云 CES mock 层测试：伪造 SDK 响应验证纯逻辑（零网络、假凭证）。

覆盖：offset 分页、alarm_region_id 注入、关联资源嵌套/平铺扁平化、
规则×资源合并改名与规范列前置、400 上抛 / 非 400 容错。
"""
import pytest
import pandas as pd

from cloudinstancehandler.hwyun.CES import CES
from cloudinstancehandler.common.exceptions import CIDParameterError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def make_fake_client(rules_pages=None, resources_pages=None, rules_error=None):
    state = {"rule_requests": [], "resource_requests": []}

    class FakeCesClient:
        def list_alarm_rules(self, request):
            state["rule_requests"].append(request)
            if rules_error:
                raise rules_error
            offset = getattr(request, "offset", None) or 0
            return FakeJsonResp(rules_pages[offset])

        def list_alarm_rule_resources(self, request):
            state["resource_requests"].append(request)
            offset = getattr(request, "offset", None) or 0
            return FakeJsonResp(resources_pages[(request.alarm_id, offset)])

    return FakeCesClient(), state


RULES_PAGES = {
    0: {"count": 3, "alarms": [
        {"alarm_id": "al-test-001", "name": "rule-test-1", "type": "SYS.ECS", "namespace": "SYS.ECS"},
        {"alarm_id": "al-test-002", "name": "rule-test-2", "type": "SYS.ECS", "namespace": "SYS.ECS"},
    ]},
    2: {"count": 3, "alarms": [
        {"alarm_id": "al-test-003", "name": "rule-test-3", "type": "SYS.VPC", "namespace": "SYS.VPC"},
    ]},
}


def test_rules_offset_pagination_and_region_tag(monkeypatch):
    ces = CES(FAKE_AK, FAKE_SK)
    client, state = make_fake_client(rules_pages=RULES_PAGES)
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)

    rules = ces.fetch_alarm_rules(region_id="cn-test-4", limit=2)
    assert len(rules) == 3
    assert [getattr(r, "offset", None) for r in state["rule_requests"][1:]] == [2]
    assert len(ces.instance_info) == 3
    assert set(ces.instance_info["alarm_region_id"]) == {"cn-test-4"}  # custom_field 注入


def test_rules_limit_clamp(monkeypatch):
    ces = CES(FAKE_AK, FAKE_SK)
    client, state = make_fake_client(rules_pages={0: {"count": 1, "alarms": [
        {"alarm_id": "al-test-001", "name": "rule-test-1"}]}})
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)

    rules = ces.fetch_alarm_rules(region_id="cn-test-4", limit=500)
    assert len(rules) == 1
    assert state["rule_requests"][0].limit == 100  # 收敛到上限


def test_rule_resources_nested_flatten_and_alarm_id_inject(monkeypatch):
    resources_pages = {
        ("al-test-001", 0): {"count": 1, "resources": [[
            {"name": "ecs", "value": "ins-test-001"},
            {"name": "ecs", "value": "ins-test-002"},
        ]]},  # 嵌套列表形态
    }
    ces = CES(FAKE_AK, FAKE_SK)
    client, _ = make_fake_client(resources_pages=resources_pages)
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)

    records = ces.fetch_alarm_rule_resources("cn-test-4", "al-test-001")
    assert len(records) == 2
    assert all(r["alarm_id"] == "al-test-001" for r in records)
    assert [r["value"] for r in records] == ["ins-test-001", "ins-test-002"]


def test_rule_resources_flat_pagination(monkeypatch):
    resources_pages = {
        ("al-test-001", 0): {"count": 3, "resources": [
            {"name": "ecs", "value": "ins-test-001"}, {"name": "ecs", "value": "ins-test-002"}]},
        ("al-test-001", 2): {"count": 3, "resources": [{"name": "ecs", "value": "ins-test-003"}]},
    }
    ces = CES(FAKE_AK, FAKE_SK)
    client, state = make_fake_client(resources_pages=resources_pages)
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)

    records = ces.fetch_alarm_rule_resources("cn-test-4", "al-test-001", limit=2)
    assert len(records) == 3  # 平铺结构不误 flatten
    assert [getattr(r, "offset", None) for r in state["resource_requests"][1:]] == [2]


def test_merge_renames_and_canonical_front(monkeypatch):
    resources_pages = {
        ("al-test-001", 0): {"count": 2, "resources": [
            {"name": "ecs", "value": "ins-test-001"}, {"name": "ecs", "value": "ins-test-002"}]},
        ("al-test-002", 0): {"count": 1, "resources": [{"name": "ecs", "value": "ins-test-003"}]},
        ("al-test-003", 0): {"count": 0, "resources": []},  # 无关联资源的规则不出现在合并结果
    }
    ces = CES(FAKE_AK, FAKE_SK)
    client, _ = make_fake_client(rules_pages=RULES_PAGES, resources_pages=resources_pages)
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)

    ces.fetch_alarm_rules(region_id="cn-test-4", limit=2)
    df = ces.fetch_alarms_associated_resources()
    assert len(df) == 3
    assert list(df.columns[:2]) == ["alarm_id", "resource_id"]  # 规范列前置
    assert {"type_name", "alarm_name", "alarm_app_type"} <= set(df.columns)  # 两侧改名
    assert "name" not in df.columns and "value" not in df.columns
    assert set(df["resource_id"]) == {"ins-test-001", "ins-test-002", "ins-test-003"}
    assert df.loc[df["alarm_id"] == "al-test-001", "alarm_name"].iloc[0] == "rule-test-1"
    assert ces.instance_data is df


def test_merge_guards():
    ces = CES(FAKE_AK, FAKE_SK)
    assert ces.fetch_alarms_associated_resources().empty  # instance_info 为空
    ces.instance_info = pd.DataFrame([{"foo": 1}])
    with pytest.raises(ValueError):
        ces.fetch_alarms_associated_resources()  # 缺 alarm_region_id/alarm_id 列


def test_400_raises_and_non_400_partial(monkeypatch):
    ces = CES(FAKE_AK, FAKE_SK)
    err400 = ClientRequestException(400, SdkError("req-test", "CES.0001", "bad param"))
    client, _ = make_fake_client(rules_error=err400)
    monkeypatch.setattr(ces, "_create_client", lambda region_id: client)
    with pytest.raises(CIDParameterError):
        ces.fetch_alarm_rules(region_id="cn-test-4")

    # 非 400：第一页成功后第二页报错 → 保留已收集部分
    ces2 = CES(FAKE_AK, FAKE_SK)
    state = {"calls": 0}

    class FlakyClient:
        def list_alarm_rules(self, request):
            state["calls"] += 1
            if state["calls"] == 1:
                return FakeJsonResp(RULES_PAGES[0])
            raise ClientRequestException(403, SdkError("req-test", "APIGW.0303", "denied"))

    monkeypatch.setattr(ces2, "_create_client", lambda region_id: FlakyClient())
    rules = ces2.fetch_alarm_rules(region_id="cn-test-4", limit=2)
    assert len(rules) == 2
