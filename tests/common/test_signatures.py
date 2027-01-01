# tests/common/test_signatures.py
"""纯逻辑层：多云接口签名契约（固化自 Temp/validate_unify_step1.py §2 与 step2.py §1§2）。

零网络、零凭证：仅 inspect 签名与模块导入。
"""
import importlib
import inspect
import pkgutil

import pytest

from cloudinstancehandler.aliyun.AliyunInstance import AliyunInstance
from cloudinstancehandler.hwyun.HwyunInstance import HwyunInstance
from cloudinstancehandler.tencentcloud.TencentCloudInstance import TencentCloudInstance
from cloudinstancehandler.volcengine.VolcInstance import VolcInstance
from cloudinstancehandler.common.BasicDataFrame import BasicDataFrame

BASES = [AliyunInstance, HwyunInstance, TencentCloudInstance, VolcInstance]

CORE = ["instance_ids", "metric_name", "time_range", "period", "region_id",
        "dimensions_df", "page_size", "field_name", "statistics_approach",
        "group_by", "rename_field_name"]


@pytest.mark.parametrize("cls", BASES, ids=lambda c: c.__name__)
def test_core_signature_order(cls):
    params = [p for p in inspect.signature(cls.fetch_metric_data).parameters if p != "self"]
    assert params[:11] == CORE, str(params)


def test_volc_async_and_aliyun_native():
    assert inspect.iscoroutinefunction(VolcInstance.fetch_metric_data)
    assert hasattr(AliyunInstance, "fetch_metric_data_native")


@pytest.mark.parametrize("cls", BASES, ids=lambda c: c.__name__)
def test_statistics_approach_none_sentinel(cls):
    assert inspect.signature(cls.fetch_metric_data).parameters["statistics_approach"].default is None


def test_statistic_metric_data_none_sentinel():
    assert inspect.signature(BasicDataFrame.statistic_metric_data).parameters["statistics_approach"].default is None


CLOUD_PACKAGES = ["aliyun", "hwyun", "tencentcloud", "volcengine"]
LEGACY = {"instance_list", "instance_id_list", "id_list"}


def test_fetch_signature_sweep():
    """全模块 fetch_* 签名普查：不得残留老实例列表参数名（动态发现，新模块自动纳入）"""
    bad = []
    fetch_count = 0
    for cloud in CLOUD_PACKAGES:
        pkg = importlib.import_module(f"cloudinstancehandler.{cloud}")
        for mi in pkgutil.iter_modules(pkg.__path__):
            mod = importlib.import_module(f"cloudinstancehandler.{cloud}.{mi.name}")
            for _, cls in inspect.getmembers(mod, inspect.isclass):
                if cls.__module__ != mod.__name__:
                    continue
                for fname, fn in inspect.getmembers(cls, predicate=inspect.isfunction):
                    if not fname.startswith("fetch_"):
                        continue
                    fetch_count += 1
                    params = set(inspect.signature(fn).parameters)
                    if params & LEGACY:
                        bad.append(f"{mod.__name__}.{cls.__name__}.{fname}: {params & LEGACY}")
    assert fetch_count > 0
    assert not bad, str(bad)


def test_cam_user_names_semantics_preserved():
    from cloudinstancehandler.tencentcloud.CAM import CAM
    assert "user_names" in inspect.signature(CAM.fetch_instance_info).parameters


@pytest.mark.parametrize("cls,expected,absent", [
    ("cloudinstancehandler.aliyun.VPC.CBWP", {"instance_ids"}, set()),
    ("cloudinstancehandler.aliyun.VPC.EIP", {"instance_ids", "ip_address_list"}, set()),
    ("cloudinstancehandler.hwyun.VPC.GEIP", {"instance_ids", "bandwidth_id_list"}, {"id_list"}),
    ("cloudinstancehandler.volcengine.VPC.EIP", {"instance_ids", "eip_address_list"}, set()),
], ids=["ali-CBWP", "ali-EIP", "hw-GEIP", "volc-EIP"])
def test_key_subclass_signatures(cls, expected, absent):
    mod_path, cls_name = cls.rsplit(".", 1)
    target = getattr(importlib.import_module(mod_path), cls_name)
    params = set(inspect.signature(target.fetch_instance_info).parameters)
    assert expected <= params
    assert not (params & absent)


@pytest.mark.parametrize("cls_path,extra", [
    ("cloudinstancehandler.aliyun.VPC.EIP", []),
    ("cloudinstancehandler.hwyun.VPC.GEIP", []),
    ("cloudinstancehandler.volcengine.VPC.BandwidthPackage", ["period"]),
], ids=["ali-EIP", "hw-GEIP", "volc-BWP"])
def test_rank_signature_unified(cls_path, extra):
    mod_path, cls_name = cls_path.rsplit(".", 1)
    target = getattr(importlib.import_module(mod_path), cls_name)
    sig = inspect.signature(target.get_eip_bandwidth_rank)
    params = [p for p in sig.parameters if p != "self"]
    assert params == ["time_range", "direction", "statistics_approach", "display_size"] + extra
    assert sig.parameters["statistics_approach"].default is None
