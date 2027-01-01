# tests/tencentcloud/test_error_handling.py
"""腾讯云三期错误位点接入 mock 测试：CAM / VPC / 基类 fetch_metric_data。

零网络、假凭证、假数据；覆盖参数级恒上抛、默认容错部分返回、strict 上抛三态。
"""
import json
import logging
import asyncio
from datetime import datetime, timedelta

import pytest

from cloudinstancehandler.tencentcloud.CAM import CAM
from cloudinstancehandler.tencentcloud.VPC import EIP, ENI
from cloudinstancehandler.tencentcloud.TencentCloudInstance import TencentCloudInstance
from cloudinstancehandler.tencentcloud import VPC as vpc_module
from cloudinstancehandler.tencentcloud import TencentCloudInstance as tci_module
from cloudinstancehandler.common.exceptions import CIDError, CIDParameterError, CIDPermissionError
from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


def sdk_error(code="InternalError", message="内部错误", request_id="req-test"):
    return TencentCloudSDKException(code, message, request_id)


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_string(self):
        return json.dumps(self._payload)


class FakeModel:
    def __init__(self, payload):
        self._payload = payload

    def to_json_string(self):
        return json.dumps(self._payload)


class FakeListUsersResp:
    def __init__(self, users, total=None):
        self.Data = [FakeModel(u) for u in users]
        self.TotalNum = len(users) if total is None else total


class FakeCAMClient:
    def __init__(self, list_handler=None, get_user_handler=None,
                 groups_handler=None, attached_handler=None):
        self.list_handler = list_handler
        self.get_user_handler = get_user_handler
        self.groups_handler = groups_handler
        self.attached_handler = attached_handler

    async def ListUsers(self, req):
        return self.list_handler(req)

    async def GetUser(self, req):
        return self.get_user_handler(req)

    async def ListGroupsForUser(self, req):
        return self.groups_handler(req)

    async def ListAttachedUserPolicies(self, req):
        return self.attached_handler(req)


def test_cam_list_users_param_raises(monkeypatch):
    cam = CAM(FAKE_AK, FAKE_SK)

    def fail(req):
        raise sdk_error("InvalidParameter", "坏参")

    monkeypatch.setattr(cam, "_create_client", lambda: FakeCAMClient(list_handler=fail))
    with pytest.raises(CIDParameterError):
        asyncio.run(cam.fetch_all_users_async())


def test_cam_list_users_tolerant_partial_and_strict(monkeypatch, caplog):
    cam = CAM(FAKE_AK, FAKE_SK)
    pages = []

    def handler(req):
        pages.append(req.Page)
        if req.Page == 1:
            return FakeListUsersResp([{"Name": "user-test-1"}], total=2)
        raise sdk_error("InternalError")

    monkeypatch.setattr(cam, "_create_client", lambda: FakeCAMClient(list_handler=handler))
    with caplog.at_level(logging.WARNING, logger="cid.TencentCloud.CAM"):
        records = asyncio.run(cam.fetch_all_users_async())
    assert records == [{"Name": "user-test-1"}]
    assert pages == [1, 2]
    assert caplog.records[-1].cid_context["method"] == "fetch_all_users_async"

    cam2 = CAM(FAKE_AK, FAKE_SK)
    cam2.strict = True

    def always_fail(req):
        raise sdk_error("InternalError")

    monkeypatch.setattr(cam2, "_create_client", lambda: FakeCAMClient(list_handler=always_fail))
    with pytest.raises(CIDError) as ei:
        asyncio.run(cam2.fetch_all_users_async())
    assert ei.value.code == "InternalError"


def test_cam_get_user_not_exist_and_param_error(monkeypatch):
    cam = CAM(FAKE_AK, FAKE_SK)

    def not_exist(req):
        raise sdk_error("ResourceNotFound.UserNotExist", "用户不存在")

    monkeypatch.setattr(cam, "_create_client", lambda: FakeCAMClient(get_user_handler=not_exist))
    assert asyncio.run(cam.fetch_user_async("user-test-none")) is None

    cam2 = CAM(FAKE_AK, FAKE_SK)

    def bad(req):
        raise sdk_error("MissingParameter.Name", "缺参")

    monkeypatch.setattr(cam2, "_create_client", lambda: FakeCAMClient(get_user_handler=bad))
    with pytest.raises(CIDParameterError):
        asyncio.run(cam2.fetch_user_async("user-test-1"))


def test_cam_groups_and_policies_error(monkeypatch):
    cam = CAM(FAKE_AK, FAKE_SK)

    def bad(req):
        raise sdk_error("InvalidParameter", "坏参")

    monkeypatch.setattr(cam, "_create_client", lambda: FakeCAMClient(groups_handler=bad))
    with pytest.raises(CIDParameterError):
        asyncio.run(cam.get_user_groups_async("user-test-1"))

    cam2 = CAM(FAKE_AK, FAKE_SK)
    cam2.strict = True

    def auth_fail(req):
        raise sdk_error("AuthFailure", "认证失败")

    monkeypatch.setattr(cam2, "_create_client",
                        lambda: FakeCAMClient(attached_handler=auth_fail))
    with pytest.raises(CIDPermissionError):
        asyncio.run(cam2.get_user_policies_async("user-test-1"))


def test_cam_fetch_instance_info_param_raises(monkeypatch):
    cam = CAM(FAKE_AK, FAKE_SK)

    def fail(req):
        raise sdk_error("InvalidParameter", "坏参")

    monkeypatch.setattr(cam, "_create_client", lambda: FakeCAMClient(list_handler=fail))
    with pytest.raises(CIDParameterError):
        asyncio.run(cam.fetch_instance_info())


class FakeVpcClient:
    def __init__(self, error):
        self.error = error

    def AssociateAddress(self, req):
        raise self.error

    def CreateNetworkInterface(self, req):
        raise self.error

    def AssociateNetworkInterfaceSecurityGroups(self, req):
        raise self.error

    def AttachNetworkInterface(self, req):
        raise self.error


def test_vpc_tolerated_returns(monkeypatch):
    monkeypatch.setattr(vpc_module.vpc_client, "VpcClient",
                        lambda *a, **k: FakeVpcClient(sdk_error("InternalError")))
    eip = EIP(FAKE_AK, FAKE_SK)
    eni = ENI(FAKE_AK, FAKE_SK)
    assert eip.AssociateEIP("ap-test", "eip-test001", instance_id="ins-test001") is None
    assert eni.CreateENI("ap-test", "vpc-test001", "subnet-test001", "eni-test") is None
    assert eni.AssociateSecurityGroups("ap-test", ["eni-test001"], ["sg-test001"]) is False
    assert eni.AssociateInstance("ap-test", "eni-test001", "ins-test001") is None


@pytest.mark.parametrize("invoke", [
    lambda eip, eni: eip.AssociateEIP("ap-test", "eip-test001", instance_id="ins-test001"),
    lambda eip, eni: eni.CreateENI("ap-test", "vpc-test001", "subnet-test001", "eni-test"),
    lambda eip, eni: eni.AssociateSecurityGroups("ap-test", ["eni-test001"], ["sg-test001"]),
    lambda eip, eni: eni.AssociateInstance("ap-test", "eni-test001", "ins-test001"),
])
def test_vpc_param_error_raises(monkeypatch, invoke):
    monkeypatch.setattr(vpc_module.vpc_client, "VpcClient",
                        lambda *a, **k: FakeVpcClient(sdk_error("InvalidParameter", "坏参")))
    with pytest.raises(CIDParameterError):
        invoke(EIP(FAKE_AK, FAKE_SK), ENI(FAKE_AK, FAKE_SK))


def test_vpc_strict_raises(monkeypatch):
    monkeypatch.setattr(vpc_module.vpc_client, "VpcClient",
                        lambda *a, **k: FakeVpcClient(sdk_error("InternalError")))
    eni = ENI(FAKE_AK, FAKE_SK)
    eni.strict = True
    with pytest.raises(CIDError) as ei:
        eni.AssociateSecurityGroups("ap-test", ["eni-test001"], ["sg-test001"])
    assert ei.value.method == "AssociateSecurityGroups"
    assert ei.value.region_id == "ap-test"


class FakeMonitorClient:
    def __init__(self, handler):
        self.handler = handler

    def GetMonitorData(self, req):
        return self.handler(req)


def _time_range():
    now = datetime.now()
    return {
        "start_datetime": now - timedelta(hours=1),
        "end_datetime": now,
        "start_timestring_iso8601": "2026-01-01T00:00:00+08:00",
        "end_timestring_iso8601": "2026-01-01T01:00:00+08:00",
    }


def test_base_fetch_metric_data_tolerant_partial(monkeypatch, caplog):
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return FakeJsonResp({"DataPoints": [{
                "Dimensions": [{"Name": "instanceId", "Value": "ins-test001"}],
                "Timestamps": [1], "Values": [42.0],
            }]})
        raise sdk_error("InternalError", "内部错误")

    monkeypatch.setattr(tci_module.monitor_client, "MonitorClient",
                        lambda *a, **k: FakeMonitorClient(handler))
    base = TencentCloudInstance(FAKE_AK, FAKE_SK)
    base.namespace = "QCE.CVM"
    with caplog.at_level(logging.WARNING, logger="cid.TencentCloud.TencentCloudInstance"):
        df = base.fetch_metric_data(["ins-test001", "ins-test002"], "CPUUtilization",
                                    _time_range(), page_size=1)
    assert len(calls) == 2
    assert len(df) == 1
    assert df.iloc[0]["instanceId"] == "ins-test001"
    assert df.iloc[0]["Value"] == 42.0
    assert caplog.records[-1].cid_context["method"] == "fetch_metric_data"
    assert caplog.records[-1].cid_context["region_id"] == "ap-guangzhou"


def test_base_fetch_metric_data_param_and_strict(monkeypatch):
    def param_handler(req):
        raise sdk_error("InvalidParameter", "坏参")

    monkeypatch.setattr(tci_module.monitor_client, "MonitorClient",
                        lambda *a, **k: FakeMonitorClient(param_handler))
    base = TencentCloudInstance(FAKE_AK, FAKE_SK)
    base.namespace = "QCE.CVM"
    with pytest.raises(CIDParameterError):
        base.fetch_metric_data(["ins-test001"], "CPUUtilization", _time_range())

    def internal_handler(req):
        raise sdk_error("InternalError", "内部错误")

    monkeypatch.setattr(tci_module.monitor_client, "MonitorClient",
                        lambda *a, **k: FakeMonitorClient(internal_handler))
    base2 = TencentCloudInstance(FAKE_AK, FAKE_SK)
    base2.namespace = "QCE.CVM"
    base2.strict = True
    with pytest.raises(CIDError) as ei:
        base2.fetch_metric_data(["ins-test001"], "CPUUtilization", _time_range())
    assert ei.value.code == "InternalError"


def test_base_fetch_metric_data_unexpected_error(monkeypatch, caplog):
    class BadResp:
        def to_json_string(self):
            raise ValueError("bad json")

    monkeypatch.setattr(tci_module.monitor_client, "MonitorClient",
                        lambda *a, **k: FakeMonitorClient(lambda req: BadResp()))
    base = TencentCloudInstance(FAKE_AK, FAKE_SK)
    base.namespace = "QCE.CVM"
    with caplog.at_level(logging.WARNING, logger="cid.TencentCloud.TencentCloudInstance"):
        df = base.fetch_metric_data(["ins-test001"], "CPUUtilization", _time_range())
    assert df.empty
    assert caplog.records[-1].cid_context["error_type"] == "unknown"  # refine：程序意外错误不误标 network

    base.strict = True
    with pytest.raises(CIDError):
        base.fetch_metric_data(["ins-test001"], "CPUUtilization", _time_range())


