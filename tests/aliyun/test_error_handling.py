# tests/aliyun/test_error_handling.py
"""阿里云三期接入模块错误路径 mock 层测试（零网络、假凭证、假数据）。

覆盖 ECS/ENI/Disks/AutoSnapshotPolicy/Snapshot、VPC/CBWP/EIP/IPv6、
SLB、NGW、AntiDDoS、RAM 的统一错误策略三态：
参数级恒上抛 CIDParameterError、默认容错保留部分/返回语义、strict 上抛 CID*。
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from cloudinstancehandler.common.exceptions import (
    CIDParameterError, CIDServerError, CIDPermissionError,
)
from cloudinstancehandler.aliyun.ECS import ECS, ENI, Disks, AutoSnapshotPolicy, Snapshot
from cloudinstancehandler.aliyun.ECS import ecs_models as ecs_sdk_models
from cloudinstancehandler.aliyun.VPC import CBWP, EIP, IPv6
from cloudinstancehandler.aliyun.SLB import SLB
from cloudinstancehandler.aliyun.NGW import NGW
from cloudinstancehandler.aliyun.AntiDDoS import AntiDDoS
from cloudinstancehandler.aliyun.RAM import RAM

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"
REGION = "cn-test"


class FakeTeaError(Exception):
    def __init__(self, code, message, status, request_id="req-test-001"):
        super().__init__(message)
        self.code = code
        self.message = message
        self.statusCode = status
        self.data = {"statusCode": status, "RequestId": request_id}


def param_err():
    return FakeTeaError("MissingParameter", "missing param", 400)


def server_err():
    return FakeTeaError("InternalError", "server boom", 500)


def perm_err():
    return FakeTeaError("Forbidden", "denied", 403)


class FakeItem:
    def __init__(self, data):
        self._data = data

    def to_map(self):
        return dict(self._data)


class FakeResp:
    def __init__(self, body):
        self.body = body


_CURRENT_MP = {}


@pytest.fixture(autouse=True)
def _inject_monkeypatch(monkeypatch):
    _CURRENT_MP["mp"] = monkeypatch
    yield
    _CURRENT_MP.clear()


def patch(obj, attr, fake):
    _CURRENT_MP["mp"].setattr(obj, attr, lambda *args, **kwargs: fake)


def patch_attr(obj, attr, value):
    _CURRENT_MP["mp"].setattr(obj, attr, value)


# ==================== ECS 族 ====================

class FakeEcsClient:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = 0

    async def describe_regions_with_options_async(self, req, runtime):
        raise server_err()

    async def describe_instances_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "param":
            raise param_err()
        if self.mode == "server":
            raise server_err()
        if self.mode == "batch-500":
            ids = json.loads(req.instance_ids)
            if ids == ["ins-test-bad"]:
                raise server_err()
            return FakeResp(SimpleNamespace(
                instances=SimpleNamespace(instance=[FakeItem({"InstanceId": ids[0]})]),
                next_token=None))
        if self.mode == "page-500":
            if self.calls == 1:
                return FakeResp(SimpleNamespace(
                    instances=SimpleNamespace(instance=[FakeItem({"InstanceId": "ins-test-001"})]),
                    next_token="tok-test-1"))
            raise server_err()
        return FakeResp(SimpleNamespace(
            instances=SimpleNamespace(instance=[FakeItem({"InstanceId": "ins-test-001"})]),
            next_token=None))

    async def modify_instance_attribute_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        raise server_err()


def test_ecs_fetch_regions_three_states():
    ecs = ECS(FAKE_AK, FAKE_SK)
    patch(ecs, "_create_ecs_client", FakeEcsClient("server"))
    assert asyncio.run(ecs.fetch_regions_async()) == []  # 默认容错
    ecs.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ecs.fetch_regions_async())


def test_ecs_paged_fetch_param_tolerant_and_strict():
    ecs = ECS(FAKE_AK, FAKE_SK)
    patch(ecs, "_create_ecs_client", FakeEcsClient("page-500"))
    # 默认容错：保留已收集的第一页
    assert len(asyncio.run(ecs.fetch_instance_info(REGION))) == 1
    ecs.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ecs.fetch_instance_info(REGION))
    ecs2 = ECS(FAKE_AK, FAKE_SK)
    patch(ecs2, "_create_ecs_client", FakeEcsClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ecs2.fetch_instance_info(REGION))


def test_ecs_batch_param_penetrates_and_partial_kept():
    ecs = ECS(FAKE_AK, FAKE_SK)
    patch(ecs, "_create_ecs_client", FakeEcsClient("batch-500"))
    records = asyncio.run(ecs.fetch_instance_info(
        REGION, instance_ids=["ins-test-bad", "ins-test-ok"], page_size=1))
    assert [r["InstanceId"] for r in records] == ["ins-test-ok"]
    ecs.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ecs.fetch_instance_info(
            REGION, instance_ids=["ins-test-bad", "ins-test-ok"], page_size=1))
    ecs2 = ECS(FAKE_AK, FAKE_SK)
    patch(ecs2, "_create_ecs_client", FakeEcsClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ecs2.fetch_instance_info(
            REGION, instance_ids=["ins-test-bad"], page_size=1))


def test_ecs_modify_instance_attribute_three_states():
    ecs = ECS(FAKE_AK, FAKE_SK)
    patch(ecs, "_create_ecs_client", FakeEcsClient("server"))
    assert asyncio.run(ecs.modify_instance_attribute(REGION, "ins-test-001")) is False
    ecs.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ecs.modify_instance_attribute(REGION, "ins-test-001"))
    ecs2 = ECS(FAKE_AK, FAKE_SK)
    patch(ecs2, "_create_ecs_client", FakeEcsClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ecs2.modify_instance_attribute(REGION, "ins-test-001"))


class FakeEniClient:
    def __init__(self, mode="server"):
        self.mode = mode
        self.calls = 0

    async def describe_network_interfaces_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "page-500" and self.calls == 1:
            return FakeResp(SimpleNamespace(
                network_interface_sets=SimpleNamespace(
                    network_interface_set=[FakeItem({"NetworkInterfaceId": "eni-test-001"})]),
                next_token="tok-test-1"))
        raise server_err()

    async def create_network_interface_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        raise server_err()

    async def attach_network_interface_with_options_async(self, req, runtime):
        raise server_err()


def test_eni_fetch_create_attach_error_paths():
    eni = ENI(FAKE_AK, FAKE_SK)
    patch(eni, "_create_ecs_client", FakeEniClient("page-500"))
    assert len(asyncio.run(eni.fetch_instance_info(REGION))) == 1
    eni.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(eni.fetch_instance_info(REGION))

    eni2 = ENI(FAKE_AK, FAKE_SK)
    patch(eni2, "_create_ecs_client", FakeEniClient("server"))
    assert asyncio.run(eni2.create_network_interface(
        REGION, "vsw-test-001", security_group_id="sg-test-001")) is None
    assert asyncio.run(eni2.attach_network_interface(
        REGION, "eni-test-001", "ins-test-001")) is None
    eni2.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(eni2.create_network_interface(
            REGION, "vsw-test-001", security_group_id="sg-test-001"))
    eni3 = ENI(FAKE_AK, FAKE_SK)
    patch(eni3, "_create_ecs_client", FakeEniClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(eni3.create_network_interface(
            REGION, "vsw-test-001", security_group_id="sg-test-001"))


class FakeDisksClient:
    def __init__(self, mode="server"):
        self.mode = mode

    async def describe_disks_with_options_async(self, req, runtime):
        raise server_err()

    async def create_snapshot_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        raise server_err()

    async def describe_snapshots_with_options_async(self, req, runtime):
        raise server_err()


def test_disks_and_snapshot_error_paths():
    disks = Disks(FAKE_AK, FAKE_SK)
    patch(disks, "_create_ecs_client", FakeDisksClient())
    assert asyncio.run(disks.fetch_instance_info(REGION)) == []
    assert asyncio.run(disks.create_snapshot(REGION, "d-test-001")) is None
    disks.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(disks.create_snapshot(REGION, "d-test-001"))
    disks2 = Disks(FAKE_AK, FAKE_SK)
    patch(disks2, "_create_ecs_client", FakeDisksClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(disks2.create_snapshot(REGION, "d-test-001"))

    snap = Snapshot(FAKE_AK, FAKE_SK)
    patch(snap, "_create_ecs_client", FakeDisksClient())
    assert asyncio.run(snap.fetch_instance_info(REGION)) == []
    snap.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(snap.fetch_instance_info(REGION))


class FakeAutoSnapshotClient:
    def __init__(self, mode="server"):
        self.mode = mode

    async def describe_auto_snapshot_policy_ex_with_options_async(self, req, runtime):
        raise server_err()

    async def describe_auto_snapshot_policy_associations_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        raise server_err()


def test_auto_snapshot_policy_error_paths():
    asp = AutoSnapshotPolicy(FAKE_AK, FAKE_SK)
    patch(asp, "_create_ecs_client", FakeAutoSnapshotClient())
    assert asyncio.run(asp.fetch_instance_info(REGION)) == []
    assert asyncio.run(asp.fetch_policy_disk_associations(
        REGION, policy_id="osp-test-001")) == []
    df = asyncio.run(asp.fetch_disk_policies(REGION, disk_ids=["d-test-001"]))
    assert df.empty
    asp.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(asp.fetch_disk_policies(REGION, disk_ids=["d-test-001"]))
    asp2 = AutoSnapshotPolicy(FAKE_AK, FAKE_SK)
    patch(asp2, "_create_ecs_client", FakeAutoSnapshotClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(asp2.fetch_policy_disk_associations(
            REGION, policy_id="osp-test-001"))


# ==================== VPC 族 ====================

class FakeCbwpClient:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = 0

    async def describe_common_bandwidth_packages_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500":
            if req.bandwidth_package_id == "cbwp-test-bad":
                raise server_err()
            return FakeResp(SimpleNamespace(
                common_bandwidth_packages=SimpleNamespace(
                    common_bandwidth_package=[FakeItem({"BandwidthPackageId": "cbwp-test-ok"})]),
                total_count=1))
        if self.mode == "page-500":
            if self.calls == 1:
                return FakeResp(SimpleNamespace(
                    common_bandwidth_packages=SimpleNamespace(
                        common_bandwidth_package=[FakeItem({"BandwidthPackageId": "cbwp-test-001"})]),
                    total_count=2))
            raise server_err()
        raise server_err()


def test_cbwp_batch_and_page_error_paths():
    cbwp = CBWP(FAKE_AK, FAKE_SK)
    patch(cbwp, "_create_vpc_client", FakeCbwpClient("batch-500"))
    records = asyncio.run(cbwp.fetch_instance_info(
        REGION, instance_ids=["cbwp-test-bad", "cbwp-test-ok"]))
    assert [r["BandwidthPackageId"] for r in records] == ["cbwp-test-ok"]
    cbwp.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(cbwp.fetch_instance_info(
            REGION, instance_ids=["cbwp-test-bad", "cbwp-test-ok"]))

    cbwp2 = CBWP(FAKE_AK, FAKE_SK)
    patch(cbwp2, "_create_vpc_client", FakeCbwpClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(cbwp2.fetch_instance_info(
            REGION, instance_ids=["cbwp-test-bad"]))

    cbwp3 = CBWP(FAKE_AK, FAKE_SK)
    patch(cbwp3, "_create_vpc_client", FakeCbwpClient("page-500"))
    assert len(asyncio.run(cbwp3.fetch_instance_info(REGION))) == 1
    cbwp3.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(cbwp3.fetch_instance_info(REGION))


class FakeEipClient:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = 0

    async def describe_eip_addresses_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500":
            if "eip-test-bad" in (req.allocation_id or ""):
                raise server_err()
            return FakeResp(SimpleNamespace(
                eip_addresses=SimpleNamespace(
                    eip_address=[FakeItem({"AllocationId": "eip-test-ok"})]),
                total_count=1))
        if self.mode == "page-500":
            if self.calls == 1:
                return FakeResp(SimpleNamespace(
                    eip_addresses=SimpleNamespace(
                        eip_address=[FakeItem({"AllocationId": "eip-test-001"})]),
                    total_count=2))
            raise server_err()
        raise server_err()

    async def associate_eip_address_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        raise server_err()


def test_eip_fetch_and_associate_error_paths():
    eip = EIP(FAKE_AK, FAKE_SK)
    patch(eip, "_create_vpc_client", FakeEipClient("batch-500"))
    records = asyncio.run(eip.fetch_instance_info(
        REGION, instance_ids=["eip-test-bad", "eip-test-ok"], page_size=1))
    assert [r["AllocationId"] for r in records] == ["eip-test-ok"]
    eip.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(eip.fetch_instance_info(
            REGION, instance_ids=["eip-test-bad", "eip-test-ok"], page_size=1))

    eip2 = EIP(FAKE_AK, FAKE_SK)
    patch(eip2, "_create_vpc_client", FakeEipClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(eip2.fetch_instance_info(
            REGION, instance_ids=["eip-test-bad"], page_size=1))

    eip3 = EIP(FAKE_AK, FAKE_SK)
    patch(eip3, "_create_vpc_client", FakeEipClient("page-500"))
    assert len(asyncio.run(eip3.fetch_instance_info(REGION))) == 1
    eip3.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(eip3.fetch_instance_info(REGION))

    eip4 = EIP(FAKE_AK, FAKE_SK)
    patch(eip4, "_create_vpc_client", FakeEipClient("server"))
    assert asyncio.run(eip4.associate_eip_address(
        REGION, "eip-test-001", "ins-test-001")) is None
    eip4.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(eip4.associate_eip_address(
            REGION, "eip-test-001", "ins-test-001"))
    eip5 = EIP(FAKE_AK, FAKE_SK)
    patch(eip5, "_create_vpc_client", FakeEipClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(eip5.associate_eip_address(
            REGION, "eip-test-001", "ins-test-001"))


class FakeIpv6Client:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = 0

    async def describe_ipv_6addresses_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500":
            if req.ipv_6address_id == "ipv6-test-bad":
                raise server_err()
            return FakeResp(SimpleNamespace(
                ipv_6addresses=SimpleNamespace(
                    ipv_6address=[FakeItem({"Ipv6AddressId": "ipv6-test-ok"})]),
                total_count=1))
        if self.mode == "page-500":
            if self.calls == 1:
                return FakeResp(SimpleNamespace(
                    ipv_6addresses=SimpleNamespace(
                        ipv_6address=[FakeItem({"Ipv6AddressId": "ipv6-test-001"})]),
                    total_count=2))
            raise server_err()
        raise server_err()


def test_ipv6_fetch_paths_error_handling():
    ipv6 = IPv6(FAKE_AK, FAKE_SK)
    patch(ipv6, "_create_vpc_client", FakeIpv6Client("batch-500"))
    records = asyncio.run(ipv6.fetch_instance_info(
        REGION, instance_ids=["ipv6-test-bad", "ipv6-test-ok"], page_size=1))
    assert [r["Ipv6AddressId"] for r in records] == ["ipv6-test-ok"]
    ipv6.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ipv6.fetch_instance_info(
            REGION, instance_ids=["ipv6-test-bad", "ipv6-test-ok"], page_size=1))

    ipv6_addr = IPv6(FAKE_AK, FAKE_SK)
    patch(ipv6_addr, "_create_vpc_client", FakeIpv6Client("server"))
    assert asyncio.run(ipv6_addr.fetch_instance_info(
        REGION, ipv6_addresses=["2001:db8::1"])) == []

    ipv6_page = IPv6(FAKE_AK, FAKE_SK)
    patch(ipv6_page, "_create_vpc_client", FakeIpv6Client("page-500"))
    assert len(asyncio.run(ipv6_page.fetch_instance_info(REGION))) == 1
    ipv6_page.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ipv6_page.fetch_instance_info(REGION))

    ipv6_param = IPv6(FAKE_AK, FAKE_SK)
    patch(ipv6_param, "_create_vpc_client", FakeIpv6Client("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ipv6_param.fetch_instance_info(
            REGION, instance_ids=["ipv6-test-bad"]))


# ==================== SLB / NGW ====================

class FakeSlbClient:
    def __init__(self, mode="server"):
        self.mode = mode

    async def describe_load_balancers_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500":
            if req.load_balancer_id == "lb-test-bad":
                raise server_err()
            return FakeResp(SimpleNamespace(
                load_balancers=SimpleNamespace(
                    load_balancer=[FakeItem({"LoadBalancerId": "lb-test-ok"})]),
                total_count=1))
        raise server_err()


def test_slb_batch_and_all_error_paths():
    slb = SLB(FAKE_AK, FAKE_SK)
    patch(slb, "_create_slb_client", FakeSlbClient("batch-500"))
    records = asyncio.run(slb.fetch_instance_info(
        REGION, instance_ids=["lb-test-bad", "lb-test-ok"], page_size=1))
    assert [r["LoadBalancerId"] for r in records] == ["lb-test-ok"]
    slb.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(slb.fetch_instance_info(
            REGION, instance_ids=["lb-test-bad", "lb-test-ok"], page_size=1))

    slb2 = SLB(FAKE_AK, FAKE_SK)
    patch(slb2, "_create_slb_client", FakeSlbClient("server"))
    assert asyncio.run(slb2.fetch_instance_info(REGION)) == []
    slb2.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(slb2.fetch_instance_info(REGION))

    slb3 = SLB(FAKE_AK, FAKE_SK)
    patch(slb3, "_create_slb_client", FakeSlbClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(slb3.fetch_instance_info(REGION))


class FakeNgwClient:
    def __init__(self, mode="server"):
        self.mode = mode
        self.calls = 0

    async def describe_nat_gateways_with_options_async(self, req, runtime):
        self.calls += 1
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500":
            if req.nat_gateway_id == "ngw-test-bad":
                raise server_err()
            return FakeResp(SimpleNamespace(
                nat_gateways=SimpleNamespace(
                    nat_gateway=[FakeItem({"NatGatewayId": "ngw-test-ok"})]),
                total_count=1))
        if self.mode == "page-500":
            if self.calls == 1:
                return FakeResp(SimpleNamespace(
                    nat_gateways=SimpleNamespace(
                        nat_gateway=[FakeItem({"NatGatewayId": "ngw-test-001"})]),
                    total_count=2))
            raise server_err()
        raise server_err()


def test_ngw_batch_and_page_error_paths():
    ngw = NGW(FAKE_AK, FAKE_SK)
    patch(ngw, "_create_vpc_client", FakeNgwClient("batch-500"))
    records = asyncio.run(ngw.fetch_instance_info(
        REGION, instance_ids=["ngw-test-bad", "ngw-test-ok"]))
    assert [r["NatGatewayId"] for r in records] == ["ngw-test-ok"]
    ngw.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ngw.fetch_instance_info(
            REGION, instance_ids=["ngw-test-bad", "ngw-test-ok"]))

    ngw2 = NGW(FAKE_AK, FAKE_SK)
    patch(ngw2, "_create_vpc_client", FakeNgwClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ngw2.fetch_instance_info(
            REGION, instance_ids=["ngw-test-bad"]))

    ngw3 = NGW(FAKE_AK, FAKE_SK)
    patch(ngw3, "_create_vpc_client", FakeNgwClient("page-500"))
    assert len(asyncio.run(ngw3.fetch_instance_info(REGION))) == 1
    ngw3.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ngw3.fetch_instance_info(REGION))


# ==================== AntiDDoS / RAM ====================

class FakeAntiDdosClient:
    def __init__(self, mode="ok"):
        self.mode = mode

    async def describe_ip_location_service_with_options_async(self, req, runtime):
        if self.mode == "param":
            raise param_err()
        if self.mode == "batch-500" and req.internet_ip == "203.0.113.2":
            raise server_err()
        if self.mode == "server":
            raise server_err()
        return FakeResp(SimpleNamespace(
            instance=FakeItem({"Ip": req.internet_ip, "Location": "test"})))


def test_antiddos_single_and_batch_error_paths():
    ddos = AntiDDoS(FAKE_AK, FAKE_SK)
    patch(ddos, "_create_antiddos_client", FakeAntiDdosClient("server"))
    assert asyncio.run(ddos.fetch_eip_location_async(
        "203.0.113.1", region_id=REGION)) is None
    ddos.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ddos.fetch_eip_location_async(
            "203.0.113.1", region_id=REGION))
    ddos2 = AntiDDoS(FAKE_AK, FAKE_SK)
    patch(ddos2, "_create_antiddos_client", FakeAntiDdosClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ddos2.fetch_eip_location_async(
            "203.0.113.1", region_id=REGION))

    ddos3 = AntiDDoS(FAKE_AK, FAKE_SK)
    patch(ddos3, "_create_antiddos_client", FakeAntiDdosClient("batch-500"))
    results = asyncio.run(ddos3.fetch_eip_location_batch_async(
        ["203.0.113.1", "203.0.113.2"], region_id=REGION))
    assert [r["Ip"] for r in results] == ["203.0.113.1"]
    ddos3.strict = True
    with pytest.raises(CIDServerError):
        asyncio.run(ddos3.fetch_eip_location_batch_async(
            ["203.0.113.1", "203.0.113.2"], region_id=REGION))
    ddos4 = AntiDDoS(FAKE_AK, FAKE_SK)
    patch(ddos4, "_create_antiddos_client", FakeAntiDdosClient("param"))
    with pytest.raises(CIDParameterError):
        asyncio.run(ddos4.fetch_eip_location_batch_async(
            ["203.0.113.1"], region_id=REGION))


class FakeRamBody:
    def to_map(self):
        return {"User": {"UserName": "test-user-001"}}


class FakeRamClient:
    def __init__(self, exc):
        self.exc = exc

    async def get_user_with_options_async(self, req, runtime):
        raise self.exc


def test_ram_fetch_user_special_and_error_states():
    ram = RAM(FAKE_AK, FAKE_SK)
    patch(ram, "_create_client", FakeRamClient(FakeTeaError("EntityNotExist.User", "no user", 404)))
    assert asyncio.run(ram.fetch_user_async("test-user-001")) is None

    ram2 = RAM(FAKE_AK, FAKE_SK)
    patch(ram2, "_create_client", FakeRamClient(param_err()))
    with pytest.raises(CIDParameterError):
        asyncio.run(ram2.fetch_user_async("test-user-001"))

    ram3 = RAM(FAKE_AK, FAKE_SK)
    patch(ram3, "_create_client", FakeRamClient(perm_err()))
    with pytest.raises(FakeTeaError):  # 非 strict：记日志后保留原重抛语义
        asyncio.run(ram3.fetch_user_async("test-user-001"))
    ram3.strict = True
    with pytest.raises(CIDPermissionError):
        asyncio.run(ram3.fetch_user_async("test-user-001"))
