# tests/hwyun/test_elb.py
"""华为云 ELB mock 层测试：伪造 SDK 客户端验证统一错误策略三态（零网络、假凭证）。"""
import pytest

from cloudinstancehandler.hwyun.ELB import ELB
from cloudinstancehandler.hwyun import ELB as elb_mod
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDPermissionError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def _err(status, code="ELB.0001", message="boom"):
    return ClientRequestException(status, SdkError("req-test", code, message))


def _raise(err):
    def _fn(request):
        raise err
    return _fn


class FakeElbClient:
    def __init__(self, fn):
        self._fn = fn

    def list_load_balancers(self, request):
        return self._fn(request)


@pytest.mark.parametrize("strict", [False, True])
def test_fetch_instance_info_400_raises(install_fake_client, strict):
    elb = ELB(FAKE_AK, FAKE_SK)
    elb.strict = strict
    install_fake_client(elb_mod, "ElbClient", FakeElbClient(_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        elb.fetch_instance_info("cn-north-4")


def test_fetch_instance_info_tolerant_keeps_partial(install_fake_client):
    elb = ELB(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def list_fn(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeJsonResp({
                "loadbalancers": [{"id": "lb-test-001"}],
                "total_count": 5,
            })
        raise _err(403, "ELB.0403", "denied")

    install_fake_client(elb_mod, "ElbClient", FakeElbClient(list_fn))
    records = elb.fetch_instance_info("cn-north-4", page_size=1)
    assert [r["id"] for r in records] == ["lb-test-001"]  # 容错保留已收集部分
    assert len(elb.instance_info) == 1
    assert calls["n"] == 2


def test_fetch_instance_info_strict_raises(install_fake_client):
    elb = ELB(FAKE_AK, FAKE_SK)
    elb.strict = True
    install_fake_client(elb_mod, "ElbClient", FakeElbClient(_raise(_err(403, "ELB.0403"))))
    with pytest.raises(CIDPermissionError):
        elb.fetch_instance_info("cn-north-4")
