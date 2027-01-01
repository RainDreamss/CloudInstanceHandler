# tests/common/test_error_policy.py
"""纯逻辑层：统一错误策略 common 层（错误上报统一化一期）。

覆盖：分类表单点规则、四云 SDK 异常提取器、_handle_fetch_error 的
strict 双态/恒上抛类别/结构化日志记录。零网络、假凭证。
"""
import logging

import pytest

from cloudinstancehandler.common.BasicDataFrame import BasicDataFrame
from cloudinstancehandler.common.exceptions import (
    CIDError, CIDParameterError, CIDServiceNotEnabledError, CIDPermissionError,
    CIDRateLimitError, CIDNetworkError, CIDServerError, CIDBusinessError,
    classify_error,
)


def test_cid_error_passthrough(caplog):
    """已结构化异常（业务码守卫自构造）复用类型与上下文，不重新分类"""
    probe = _Probe()
    e = CIDBusinessError("business fail", code="403", request_id="req-test")
    with caplog.at_level(logging.WARNING, logger="cid.TestCloud._Probe"):
        assert probe._handle_fetch_error(e, method="fetch_alarm_rules", region_id="cn-test") is None
    assert caplog.records[-1].cid_context["error_type"] == "business"
    assert e.cloud == "TestCloud" and e.method == "fetch_alarm_rules" and e.region_id == "cn-test"
    probe.strict = True
    with pytest.raises(CIDBusinessError) as ei:
        probe._handle_fetch_error(e, method="m")
    assert ei.value is e  # 原实例直抛，不重复包装
from cloudinstancehandler.aliyun.AliyunInstance import AliyunInstance
from cloudinstancehandler.hwyun.HwyunInstance import HwyunInstance
from cloudinstancehandler.tencentcloud.TencentCloudInstance import TencentCloudInstance
from cloudinstancehandler.volcengine.VolcInstance import VolcInstance


class _Probe(BasicDataFrame):
    def __init__(self):
        super().__init__()
        self.csp_name = "TestCloud"


# ==================== 分类表 ====================

@pytest.mark.parametrize("status,code,message,expected", [
    (400, None, "bad request", CIDParameterError),
    (None, "MissingParameter.GroupId", "缺参", CIDParameterError),
    (None, "InvalidParameter", "坏参", CIDParameterError),
    (400, "ServiceNotEnabled", "not enabled", CIDServiceNotEnabledError),  # 优先于 400
    (None, "ResourceCenterNotEnabled", "", CIDServiceNotEnabledError),
    (403, None, "denied", CIDPermissionError),
    (401, None, "unauthorized", CIDPermissionError),
    (None, "AuthFailure.SecretIdNotFound", "", CIDPermissionError),
    (None, "ImplicitDeny", "", CIDPermissionError),
    (429, None, "too many", CIDRateLimitError),
    (None, "Throttling.User", "", CIDRateLimitError),
    (None, "RequestLimitExceeded", "", CIDRateLimitError),
    (500, None, "internal", CIDServerError),
    (503, None, "unavailable", CIDServerError),
    (200, "500", "business fail", CIDBusinessError),
    (None, None, "connection reset", CIDError),  # 无状态无码 → 未知（网络由助手按异常类型识别）
    (None, "InternalError", "weird", CIDError),  # 有码无状态 → 未知，不误判网络
], ids=[
    "400", "missing-param", "invalid-param", "svc-not-enabled-400", "svc-not-enabled-code",
    "403", "401", "authfailure", "implicitdeny", "429", "throttling", "requestlimit",
    "500", "503", "business", "no-status-no-code", "unknown",
])
def test_classify(status, code, message, expected):
    assert classify_error(status, code, message) is expected


# ==================== 四云提取器（真实 SDK 异常对象） ====================

def test_extractor_aliyun_tea():
    from Tea.exceptions import TeaException
    e = TeaException({"code": "InvalidParameter", "message": "bad",
                      "data": {"statusCode": 400, "RequestId": "req-test"}})
    info = AliyunInstance._extract_sdk_error(e)
    assert info == {"status": 400, "code": "InvalidParameter",
                    "message": "bad", "request_id": "req-test"}


def test_extractor_hwyun():
    from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError
    e = ClientRequestException(403, SdkError("req-test", "APIGW.0303", "denied"))
    info = HwyunInstance._extract_sdk_error(e)
    assert info == {"status": 403, "code": "APIGW.0303",
                    "message": "denied", "request_id": "req-test"}


def test_extractor_tencent():
    from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
    e = TencentCloudSDKException("AuthFailure", "认证失败", "req-test")
    info = TencentCloudInstance._extract_sdk_error(e)
    assert info == {"status": None, "code": "AuthFailure",
                    "message": "认证失败", "request_id": "req-test"}


def test_extractor_volc_body_json():
    from volcenginesdkcore.rest import ApiException
    e = ApiException(status=400, reason="Bad Request")
    e.body = ('{"ResponseMetadata":{"RequestId":"req-test",'
              '"Error":{"Code":"ServiceNotEnabled","Message":"not enabled"}}}')
    info = VolcInstance._extract_sdk_error(e)
    assert info == {"status": 400, "code": "ServiceNotEnabled",
                    "message": "not enabled", "request_id": "req-test"}
    # 分类联动：400 + ServiceNotEnabled → 服务未开通（恒上抛）而非参数级
    assert classify_error(info["status"], info["code"], info["message"]) is CIDServiceNotEnabledError


def test_extractor_volc_bad_body_fallback():
    from volcenginesdkcore.rest import ApiException
    e = ApiException(status=500, reason="Internal Error")
    e.body = "not-json"
    info = VolcInstance._extract_sdk_error(e)
    assert info["status"] == 500
    assert info["code"] is None
    assert info["message"] == "Internal Error"  # 回退 reason


# ==================== _handle_fetch_error 策略 ====================

class _FakeSDKError(Exception):
    """模拟 SDK 异常形态（真实异常类，raise ... from 需要 BaseException）"""
    def __init__(self, status=403, code="AccessDenied", message="denied", request_id="req-test"):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id


def _fake_error(status=403, code="AccessDenied", message="denied", request_id="req-test"):
    return _FakeSDKError(status=status, code=code, message=message, request_id=request_id)


def test_strict_default_false():
    assert _Probe().strict is False


def test_tolerant_logs_and_returns(caplog):
    probe = _Probe()
    e = _fake_error()
    with caplog.at_level(logging.WARNING, logger="cid.TestCloud._Probe"):
        result = probe._handle_fetch_error(e, method="fetch_instance_info", region_id="cn-test")
    assert result is None  # 容错：返回 None，由调用方法控制 break/返回部分
    rec = caplog.records[-1]
    assert rec.levelno == logging.WARNING
    ctx = rec.cid_context
    assert ctx["error_type"] == "permission"
    assert ctx["cloud"] == "TestCloud"
    assert ctx["method"] == "fetch_instance_info"
    assert ctx["region_id"] == "cn-test"
    assert ctx["request_id"] == "req-test"


def test_strict_raises_structured():
    probe = _Probe()
    probe.strict = True
    e = _fake_error()
    with pytest.raises(CIDPermissionError) as ei:
        probe._handle_fetch_error(e, method="fetch_alarm_rules")
    exc = ei.value
    assert exc.error_type == "permission"
    assert exc.code == "AccessDenied"
    assert exc.request_id == "req-test"
    assert exc.original is e
    assert exc.__cause__ is e
    assert exc.to_dict()["method"] == "fetch_alarm_rules"


@pytest.mark.parametrize("strict", [False, True])
def test_parameter_always_raises(strict):
    probe = _Probe()
    probe.strict = strict
    with pytest.raises(CIDParameterError):
        probe._handle_fetch_error(_fake_error(status=400, code=None), method="m")


@pytest.mark.parametrize("strict", [False, True])
def test_service_not_enabled_always_raises(strict):
    probe = _Probe()
    probe.strict = strict
    with pytest.raises(CIDServiceNotEnabledError):
        probe._handle_fetch_error(
            _fake_error(status=400, code="ServiceNotEnabled", message="not enabled"), method="m")


def test_network_tolerant_and_strict(caplog):
    probe = _Probe()
    e = ConnectionError("connection reset")  # 连接类异常按类型识别为网络错误
    with caplog.at_level(logging.WARNING, logger="cid.TestCloud._Probe"):
        assert probe._handle_fetch_error(e, method="m") is None
    probe.strict = True
    with pytest.raises(CIDNetworkError):
        probe._handle_fetch_error(e, method="m")


def test_unexpected_error_unknown_not_network():
    """程序意外错误（无状态无码、非连接类）归未知，不误标 network"""
    probe = _Probe()
    probe.strict = True
    with pytest.raises(CIDError) as ei:
        probe._handle_fetch_error(ValueError("unexpected processing error"), method="m")
    assert type(ei.value) is CIDError
