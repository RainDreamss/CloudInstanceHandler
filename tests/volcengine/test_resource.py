# tests/volcengine/test_resource.py
"""火山云 Resource（SDK 版）mock 层测试：伪造 SDK 响应验证纯逻辑（零网络、假凭证）。

覆盖：NextToken 分页、快照覆盖语义、max_pages 抽样、filter 键名转换、
sort 枚举校验（SDK）、counts 分组校验与统一列、400 上抛 / 非 400 容错保留部分、
服务状态查询与开通方法。
"""
import asyncio

import pytest

from cloudinstancehandler.volcengine.Resource import Resource
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDServerError
import volcenginesdkresourcecenter as rc
from volcenginesdkcore.rest import ApiException

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeDictResp:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self):
        return self._payload


def record(rid):
    return {"resource_id": rid, "resource_name": f"name-{rid}", "service": "vpc",
            "resource_type": "vpc:vpc", "region": "cn-test-1"}


def make_fake_api(search_pages=None, counts_payload=None, status_payload=None,
                  search_error_on_call=None, status_error=None, enable_error=None):
    state = {"search_requests": [], "calls": 0}

    class FakeApi:
        def search_resources(self, request):
            state["calls"] += 1
            state["search_requests"].append(request)
            if search_error_on_call and state["calls"] == search_error_on_call:
                raise ApiException(status=500, reason="Internal Error")
            token = getattr(request, "next_token", None)
            return FakeDictResp(search_pages[token])

        def get_resource_counts(self, request):
            return FakeDictResp(counts_payload)

        def get_resource_center_status(self, request):
            if status_error:
                raise status_error
            return FakeDictResp(status_payload)

        def enable_resource_center(self, request):
            if enable_error:
                raise enable_error
            return FakeDictResp({})

    return FakeApi(), state


def test_search_pagination_and_snapshot_overwrite(monkeypatch):
    pages = {
        None: {"resources": [record("res-test-001")], "next_token": "token-test-2"},
        "token-test-2": {"resources": [record("res-test-002")], "next_token": None},
    }
    res = Resource(FAKE_AK, FAKE_SK)
    api, state = make_fake_api(search_pages=pages)
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)

    records = asyncio.run(res.fetch_instance_info(sleep_time=0))
    assert [r["resource_id"] for r in records] == ["res-test-001", "res-test-002"]
    assert len(res.instance_info) == 2
    assert state["search_requests"][1].next_token == "token-test-2"

    # 第二次拉取：全量快照覆盖而非追加
    pages2 = {None: {"resources": [record("res-test-003")], "next_token": None}}
    api2, _ = make_fake_api(search_pages=pages2)
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api2)
    asyncio.run(res.fetch_instance_info(sleep_time=0))
    assert len(res.instance_info) == 1
    assert res.instance_info.iloc[0]["resource_id"] == "res-test-003"


def test_max_pages_sampling(monkeypatch):
    pages = {None: {"resources": [record("res-test-001")], "next_token": "token-test-2"}}
    res = Resource(FAKE_AK, FAKE_SK)
    api, state = make_fake_api(search_pages=pages)
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)

    records = asyncio.run(res.fetch_instance_info(max_pages=1, sleep_time=0))
    assert len(records) == 1
    assert len(state["search_requests"]) == 1  # 有 next_token 也不再翻页


def test_filter_key_mapping_and_passthrough():
    converted = Resource._build_sdk_filter(
        [{"Key": "service", "MatchType": "equals", "Values": ["vpc"]}],
        rc.FilterForSearchResourcesInput)
    assert converted[0].key == "service"
    assert converted[0].match_type == "equals"
    assert converted[0].values == ["vpc"]

    snake = Resource._build_sdk_filter(
        [{"key": "region", "match_type": "equals", "values": ["cn-test-1"]}],
        rc.FilterForSearchResourcesInput)
    assert snake[0].key == "region"

    model = rc.FilterForSearchResourcesInput(key="service")
    assert Resource._build_sdk_filter([model], rc.FilterForSearchResourcesInput)[0] is model
    assert Resource._build_sdk_filter(None, rc.FilterForSearchResourcesInput) is None


def test_sort_enum_validation(monkeypatch):
    res = Resource(FAKE_AK, FAKE_SK)
    api, state = make_fake_api(search_pages={})
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)
    with pytest.raises(ValueError):  # SDK 枚举校验，发起请求前即失败
        asyncio.run(res.fetch_instance_info(sort_by="BadField"))
    with pytest.raises(ValueError):
        asyncio.run(res.fetch_instance_info(sort_order="bad"))
    assert not state["search_requests"]


def test_counts_validation_and_unified_columns(monkeypatch):
    res = Resource(FAKE_AK, FAKE_SK)
    api, _ = make_fake_api(counts_payload={"resource_counts": [
        {"count": 2, "group_name": "vpc:vpc"}, {"count": 1, "group_name": "iam:user"}]})
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)

    with pytest.raises(ValueError):
        asyncio.run(res.fetch_resource_counts(group_by_key="BadKey"))

    df = asyncio.run(res.fetch_resource_counts(group_by_key="ResourceType"))
    assert list(df.columns) == ["count", "group_name"]
    assert df["count"].sum() == 3


def test_400_raises_non_400_keeps_partial(monkeypatch):
    res = Resource(FAKE_AK, FAKE_SK)
    api, _ = make_fake_api(search_error_on_call=1)
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)

    # 400 参数级上抛
    class BadRequestApi:
        def search_resources(self, request):
            raise ApiException(status=400, reason="Bad Request")
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: BadRequestApi())
    with pytest.raises(CIDParameterError):
        asyncio.run(res.fetch_instance_info())

    # 非 400：第二页失败保留第一页
    pages = {None: {"resources": [record("res-test-001")], "next_token": "token-test-2"}}
    api2, _ = make_fake_api(search_pages=pages, search_error_on_call=2)
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api2)
    records = asyncio.run(res.fetch_instance_info(sleep_time=0))
    assert [r["resource_id"] for r in records] == ["res-test-001"]


def test_service_status_and_enable(monkeypatch):
    res = Resource(FAKE_AK, FAKE_SK)
    api, _ = make_fake_api(status_payload={"service_status": "Enabled", "init_status": "Finished"})
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)
    assert asyncio.run(res.fetch_service_status())["service_status"] == "Enabled"
    assert asyncio.run(res.enable_service()) is True

    # 非 400 容错：状态返回空 dict、开通返回 False
    api2, _ = make_fake_api(status_error=ApiException(status=500, reason="err"),
                            enable_error=ApiException(status=500, reason="err"))
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api2)
    assert asyncio.run(res.fetch_service_status()) == {}
    assert asyncio.run(res.enable_service()) is False

    # 400 上抛
    api3, _ = make_fake_api(status_error=ApiException(status=400, reason="Bad Request"))
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api3)
    with pytest.raises(CIDParameterError):
        asyncio.run(res.fetch_service_status())


def test_strict_mode_raises_server_error(monkeypatch):
    """strict=True：原本容错保留部分的 500 也上抛"""
    res = Resource(FAKE_AK, FAKE_SK)
    res.strict = True
    api, _ = make_fake_api(search_error_on_call=1)  # 500
    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: api)
    with pytest.raises(CIDServerError):
        asyncio.run(res.fetch_instance_info())


def test_service_not_enabled_always_raises(monkeypatch):
    """ServiceNotEnabled 以 400 返回，但分类为服务未开通（恒上抛，非参数级）"""
    from cloudinstancehandler.common.exceptions import CIDServiceNotEnabledError
    res = Resource(FAKE_AK, FAKE_SK)

    class NotEnabledApi:
        def search_resources(self, request):
            e = ApiException(status=400, reason="Bad Request")
            e.body = ('{"ResponseMetadata":{"RequestId":"req-test",'
                      '"Error":{"Code":"ServiceNotEnabled","Message":"not enabled"}}}')
            raise e

    monkeypatch.setattr(res, "_create_api_instance", lambda region_id: NotEnabledApi())
    with pytest.raises(CIDServiceNotEnabledError):
        asyncio.run(res.fetch_instance_info())
