# tests/hwyun/test_iam.py
"""华为云 IAM mock 层测试：伪造 SDK 客户端验证统一错误策略三态（零网络、假凭证）。

覆盖：fetch_regions / fetch_projects / fetch_instance_info / fetch_users_batch_async 的
参数级恒上抛、容错返回空/部分、strict 上抛。
"""
import pandas as pd
import pytest

from cloudinstancehandler.hwyun.IAM import IAM
from cloudinstancehandler.hwyun import IAM as iam_mod
from cloudinstancehandler.common.exceptions import CIDParameterError, CIDPermissionError
from huaweicloudsdkcore.exceptions.exceptions import ClientRequestException, SdkError

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


class FakeJsonResp:
    def __init__(self, payload):
        self._payload = payload

    def to_json_object(self):
        return self._payload


def _err(status, code="IAM.0001", message="boom"):
    return ClientRequestException(status, SdkError("req-test", code, message))


def _raise(err):
    def _fn(request):
        raise err
    return _fn


class FakeIamClient:
    def __init__(self, regions_fn=None, users_fn=None, projects_fn=None):
        self._regions_fn = regions_fn
        self._users_fn = users_fn
        self._projects_fn = projects_fn

    def keystone_list_regions(self, request):
        return self._regions_fn(request)

    def keystone_list_users(self, request):
        return self._users_fn(request)

    def keystone_list_projects(self, request):
        return self._projects_fn(request)


def test_fetch_regions_error_states(install_fake_client):
    iam = IAM(FAKE_AK, FAKE_SK)
    install_fake_client(iam_mod, "IamClient", FakeIamClient(regions_fn=_raise(_err(403))))
    assert iam.fetch_regions() == []
    assert iam.regions.empty

    iam2 = IAM(FAKE_AK, FAKE_SK)
    install_fake_client(iam_mod, "IamClient", FakeIamClient(regions_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        iam2.fetch_regions()

    iam3 = IAM(FAKE_AK, FAKE_SK)
    iam3.strict = True
    install_fake_client(iam_mod, "IamClient", FakeIamClient(regions_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        iam3.fetch_regions()


def test_fetch_projects_error_states(install_fake_client):
    iam = IAM(FAKE_AK, FAKE_SK)
    install_fake_client(iam_mod, "IamClient", FakeIamClient(projects_fn=_raise(_err(403))))
    assert iam.fetch_projects() == []
    assert iam.projects.empty

    iam2 = IAM(FAKE_AK, FAKE_SK)
    install_fake_client(iam_mod, "IamClient", FakeIamClient(projects_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        iam2.fetch_projects()

    iam3 = IAM(FAKE_AK, FAKE_SK)
    iam3.strict = True
    install_fake_client(iam_mod, "IamClient", FakeIamClient(projects_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        iam3.fetch_projects()


def test_fetch_instance_info_error_states(install_fake_client):
    iam = IAM(FAKE_AK, FAKE_SK)
    iam.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(403))))
    assert iam.fetch_instance_info() == []

    iam2 = IAM(FAKE_AK, FAKE_SK)
    iam2.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        iam2.fetch_instance_info()

    iam3 = IAM(FAKE_AK, FAKE_SK)
    iam3.strict = True
    iam3.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        iam3.fetch_instance_info()


async def test_fetch_users_batch_async_error_states(install_fake_client):
    # 参数级：经 fetch_single / gather 结果 / 结果循环仍须上抛
    iam = IAM(FAKE_AK, FAKE_SK)
    iam.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(400))))
    with pytest.raises(CIDParameterError):
        await iam.fetch_users_batch_async(["user-test"])

    # 容错：单个用户查询失败记日志后跳过，返回空列表
    iam2 = IAM(FAKE_AK, FAKE_SK)
    iam2.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(403))))
    assert await iam2.fetch_users_batch_async(["user-test"]) == []

    # strict：权限错误上抛
    iam3 = IAM(FAKE_AK, FAKE_SK)
    iam3.strict = True
    iam3.projects = pd.DataFrame([{"domain_id": "domain-test"}])
    install_fake_client(iam_mod, "IamClient", FakeIamClient(users_fn=_raise(_err(403))))
    with pytest.raises(CIDPermissionError):
        await iam3.fetch_users_batch_async(["user-test"])
