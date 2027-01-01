# tests/hwyun/test_hwyun_instance.py
"""华为云基类 fetch_metric_data 时间窗错误处理测试（零网络、假凭证）。

重点验证 D 类位点：统一错误策略接入后，出错窗口仍推进到下一窗口（不会无限重试），
参数级恒上抛与 strict 上抛语义同时生效。
"""
import pytest

from cloudinstancehandler.hwyun.HwyunInstance import HwyunInstance
from cloudinstancehandler.hwyun import HwyunInstance as hwyun_mod
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDPermissionError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"
TIME_RANGE = {"start_timestamp": 0, "end_timestamp": 200000}  # period=60 → 两窗口


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def _err(status, code="CES.0001", message="boom"):
    return ClientRequestException(status, SdkError("req-test", code, message))


def _raise(err):
    def _fn(request):
        raise err
    return _fn


def _payload():
    return {"metrics": [{
        "dimensions": [{"name": "id", "value": "ins-test-001"}],
        "datapoints": [{"timestamp": 1000, "max": 1.5}],
    }]}


class FakeCesClient:
    def __init__(self, fn):
        self._fn = fn

    def batch_list_metric_data(self, request):
        return self._fn(request)


def _call(base):
    return base.fetch_metric_data(
        instance_ids=["ins-test-001"],
        metric_name="cpu_util",
        time_range=TIME_RANGE,
        period="60",
        region_id="cn-north-4",
        sleep_time=0,
    )


def test_fetch_metric_data_tolerant_advances_window(install_fake_client):
    base = HwyunInstance(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def batch_fn(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _err(403, "CES.0403", "denied")
        return FakeJsonResp(_payload())

    install_fake_client(hwyun_mod, "CesV1.CesClient", FakeCesClient(batch_fn))
    df = _call(base)
    assert calls["n"] == 2  # 第一窗口失败后推进到第二窗口，未无限重试
    assert len(df) == 1
    assert df.iloc[0]["max"] == 1.5


def test_fetch_metric_data_tolerant_all_windows_fail_stops(install_fake_client):
    base = HwyunInstance(FAKE_AK, FAKE_SK)
    calls = {"n": 0}

    def batch_fn(request):
        calls["n"] += 1
        raise _err(403, "CES.0403", "denied")

    install_fake_client(hwyun_mod, "CesV1.CesClient", FakeCesClient(batch_fn))
    df = _call(base)
    assert df.empty
    assert calls["n"] == 2  # 两个时间窗各请求一次后结束


@pytest.mark.parametrize("strict", [False, True])
def test_fetch_metric_data_400_raises(install_fake_client, strict):
    base = HwyunInstance(FAKE_AK, FAKE_SK)
    base.strict = strict
    install_fake_client(hwyun_mod, "CesV1.CesClient", FakeCesClient(_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        _call(base)


def test_fetch_metric_data_strict_raises(install_fake_client):
    base = HwyunInstance(FAKE_AK, FAKE_SK)
    base.strict = True
    install_fake_client(hwyun_mod, "CesV1.CesClient", FakeCesClient(_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        _call(base)
