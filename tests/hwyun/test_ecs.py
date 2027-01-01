# tests/hwyun/test_ecs.py
"""华为云 ECS mock 层测试：伪造 SDK 客户端验证统一错误策略三态（零网络、假凭证）。

覆盖：query_ins_info / fetch_instance_info / get_spec_data 的
参数级恒上抛、容错保留已收集部分、strict 上抛三类行为。
"""
import pytest

from cloudinstancehandler.hwyun.ECS import ECS
from cloudinstancehandler.hwyun import ECS as ecs_mod
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDPermissionError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def _err(status, code="ECS.0001", message="boom"):
    return ClientRequestException(status, SdkError("req-test", code, message))


def _raise(err):
    def _fn(request):
        raise err
    return _fn


class FakeEcsClient:
    def __init__(self, list_fn=None, nova_fn=None, flavor_fn=None):
        self._list_fn = list_fn
        self._nova_fn = nova_fn
        self._flavor_fn = flavor_fn

    def list_cloud_servers(self, request):
        return self._list_fn(request)

    def nova_list_servers_details(self, request):
        return self._nova_fn(request)

    def list_flavors(self, request):
        return self._flavor_fn(request)


@pytest.mark.parametrize("strict", [False, True])
def test_query_ins_info_400_raises(install_fake_client, strict):
    ecs = ECS(FAKE_AK, FAKE_SK)
    ecs.strict = strict
    client = FakeEcsClient(list_fn=_raise(_err(400)))
    install_fake_client(ecs_mod, "EcsClient", client)
    with pytest.raises(CIDParameterError) as ei:
        ecs.query_ins_info("cn-north-4", ["ins-test-001"])
    assert isinstance(ei.value.__cause__, ClientRequestException)


def test_query_ins_info_tolerant_keeps_partial(install_fake_client):
    ecs = ECS(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def list_fn(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeJsonResp({"servers": [{"id": "ins-test-001"}]})
        raise _err(403, "ECS.0403", "denied")

    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(list_fn=list_fn))
    records = ecs.query_ins_info("cn-north-4", ["ins-test-001", "ins-test-002"], page_size=1)
    assert [r["id"] for r in records] == ["ins-test-001"]  # 容错保留已收集部分
    assert len(ecs.instance_info) == 1
    assert calls["n"] == 2


def test_query_ins_info_strict_raises(install_fake_client):
    ecs = ECS(FAKE_AK, FAKE_SK)
    ecs.strict = True
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(list_fn=_raise(_err(403, "ECS.0403"))))
    with pytest.raises(CIDPermissionError):
        ecs.query_ins_info("cn-north-4", ["ins-test-001"])


def test_fetch_instance_info_error_states(install_fake_client):
    ecs = ECS(FAKE_AK, FAKE_SK)
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(nova_fn=_raise(_err(403))))
    assert ecs.fetch_instance_info("cn-north-4") == []

    ecs2 = ECS(FAKE_AK, FAKE_SK)
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(nova_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        ecs2.fetch_instance_info("cn-north-4")

    ecs3 = ECS(FAKE_AK, FAKE_SK)
    ecs3.strict = True
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(nova_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        ecs3.fetch_instance_info("cn-north-4")


def test_get_spec_data_error_states(install_fake_client):
    ecs = ECS(FAKE_AK, FAKE_SK)
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(flavor_fn=_raise(_err(403))))
    assert ecs.get_spec_data().empty  # 容错返回空表
    assert ecs.specification_data.empty

    ecs2 = ECS(FAKE_AK, FAKE_SK)
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(flavor_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        ecs2.get_spec_data()

    ecs3 = ECS(FAKE_AK, FAKE_SK)
    ecs3.strict = True
    install_fake_client(ecs_mod, "EcsClient", FakeEcsClient(flavor_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        ecs3.get_spec_data()
