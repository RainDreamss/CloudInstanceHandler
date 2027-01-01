# tests/hwyun/test_vpc.py
"""华为云 VPC 模块（GEIP / GBWP / PORT）mock 层错误路径测试（零网络、假凭证）。

覆盖：参数级恒上抛、容错保留已收集部分、strict 上抛、
以及 PORT 并发单任务失败跳过/上抛语义。
"""
import pytest

from cloudinstancehandler.hwyun.VPC import GEIP, GBWP, PORT
from cloudinstancehandler.hwyun import VPC as vpc_mod
from cloudinstancehandler.common.exceptions import (
    CIDError, CIDParameterError, CIDPermissionError,
)
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def _err(status, code="VPC.0001", message="boom"):
    return ClientRequestException(status, SdkError("req-test", code, message))


def _raise(err):
    def _fn(request):
        raise err
    return _fn


class FakeGeipClient:
    def __init__(self, eips_fn=None, bandwidths_fn=None):
        self._eips_fn = eips_fn
        self._bandwidths_fn = bandwidths_fn

    def list_global_eips(self, request):
        return self._eips_fn(request)

    def list_internet_bandwidths(self, request):
        return self._bandwidths_fn(request)


class FakeVpcClient:
    def __init__(self, show_fn):
        self._show_fn = show_fn

    def neutron_show_port(self, request):
        return self._show_fn(request)


@pytest.mark.parametrize("strict", [False, True])
def test_geip_400_raises(install_fake_client, strict):
    geip = GEIP(FAKE_AK, FAKE_SK)
    geip.strict = strict
    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(eips_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        geip.fetch_instance_info()


def test_geip_tolerant_keeps_partial_and_strict_raises(install_fake_client):
    geip = GEIP(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def eips_fn(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeJsonResp({
                "global_eips": [{"id": "geip-test-001"}],
                "total_count": 2,
            })
        raise _err(403, "GEIP.0403", "denied")

    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(eips_fn=eips_fn))
    records = geip.fetch_instance_info(page_size=1)
    assert [r["id"] for r in records] == ["geip-test-001"]  # 容错保留已收集部分
    assert len(geip.instance_info) == 1
    assert calls["n"] == 2

    geip2 = GEIP(FAKE_AK, FAKE_SK)
    geip2.strict = True
    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(eips_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        geip2.fetch_instance_info()


@pytest.mark.parametrize("strict", [False, True])
def test_gbwp_400_raises(install_fake_client, strict):
    gbwp = GBWP(FAKE_AK, FAKE_SK)
    gbwp.strict = strict
    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(bandwidths_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        gbwp.fetch_instance_info()


def test_gbwp_tolerant_keeps_partial_and_strict_raises(install_fake_client):
    gbwp = GBWP(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def bandwidths_fn(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return FakeJsonResp({
                "internet_bandwidths": [{"id": "gbwp-test-001"}],
                "total_count": 2,
            })
        raise _err(403, "GEIP.0403", "denied")

    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(bandwidths_fn=bandwidths_fn))
    records = gbwp.fetch_instance_info(page_size=1)
    assert [r["id"] for r in records] == ["gbwp-test-001"]  # 容错保留已收集部分
    assert len(gbwp.instance_info) == 1
    assert calls["n"] == 2

    gbwp2 = GBWP(FAKE_AK, FAKE_SK)
    gbwp2.strict = True
    install_fake_client(vpc_mod, "GeipClient", FakeGeipClient(bandwidths_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        gbwp2.fetch_instance_info()


async def test_port_tolerant_keeps_partial_and_strict_raises(install_fake_client):
    def show_fn(request):
        if request.port_id == "port-test-002":
            raise _err(403, "VPC.0403", "denied")
        return FakeJsonResp({"port": {"id": request.port_id}})

    port = PORT(FAKE_AK, FAKE_SK)
    install_fake_client(vpc_mod, "hwvpcv2.VpcClient", FakeVpcClient(show_fn))
    records = await port.fetch_instance_info_async(
        "cn-north-4", ["port-test-001", "port-test-002"], max_concurrency=2)
    assert [r["id"] for r in records] == ["port-test-001"]  # 失败任务跳过，保留成功部分

    port2 = PORT(FAKE_AK, FAKE_SK)
    port2.strict = True
    install_fake_client(vpc_mod, "hwvpcv2.VpcClient", FakeVpcClient(show_fn))
    with pytest.raises(CIDPermissionError):
        await port2.fetch_instance_info_async(
            "cn-north-4", ["port-test-001", "port-test-002"], max_concurrency=2)


async def test_port_400_raises(install_fake_client):
    port = PORT(FAKE_AK, FAKE_SK)
    install_fake_client(
        vpc_mod, "hwvpcv2.VpcClient", FakeVpcClient(_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        await port.fetch_instance_info_async("cn-north-4", ["port-test-001"])


async def test_port_unexpected_exception_handled(install_fake_client):
    def show_fn(request):
        if request.port_id == "port-test-002":
            raise ValueError("unexpected")
        return FakeJsonResp({"port": {"id": request.port_id}})

    port = PORT(FAKE_AK, FAKE_SK)
    install_fake_client(vpc_mod, "hwvpcv2.VpcClient", FakeVpcClient(show_fn))
    records = await port.fetch_instance_info_async(
        "cn-north-4", ["port-test-001", "port-test-002"], max_concurrency=2)
    assert [r["id"] for r in records] == ["port-test-001"]

    port2 = PORT(FAKE_AK, FAKE_SK)
    port2.strict = True
    install_fake_client(vpc_mod, "hwvpcv2.VpcClient", FakeVpcClient(show_fn))
    with pytest.raises(CIDError):  # ValueError 意外错误归未知（refine 后不再误标 network）
        await port2.fetch_instance_info_async(
            "cn-north-4", ["port-test-001", "port-test-002"], max_concurrency=2)
