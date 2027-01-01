# tests/common/test_rank_offline.py
"""纯逻辑层：get_eip_bandwidth_rank 离线功能验证
（固化自 Temp/validate_unify_step2.py §3§4§5）。monkeypatch 掉 fetch/绑定查询，零网络。"""
import asyncio
import re
from pathlib import Path

import pandas as pd

from cloudinstancehandler.aliyun.VPC import EIP as AliEIP
from cloudinstancehandler.hwyun.VPC import GEIP as HWGEIP
from cloudinstancehandler.common.funcs import get_time_range


def test_aliyun_rank_offline(monkeypatch):
    tr = get_time_range(start_offset_minutes=5, print_time_range=False)
    ali = AliEIP("ak", "sk")
    ali.instance_info = pd.DataFrame({"AllocationId": ["eip-a", "eip-b"],
                                      "RegionId": ["cn-hangzhou"] * 2})
    captured = []

    def fake_fetch(**kwargs):
        captured.append(kwargs)
        stat = kwargs["statistics_approach"][0]
        col = f'{kwargs["rename_field_name"]}_{stat}'
        return pd.DataFrame({"instanceId": ["eip-a", "eip-b"], col: [1.0, 5.0]})

    async def fake_qbi(return_raw=False, input_df=None, **kw):
        return input_df

    monkeypatch.setattr(ali, "fetch_metric_data", fake_fetch)
    monkeypatch.setattr(ali, "query_binded_info", fake_qbi)
    rank = asyncio.run(ali.get_eip_bandwidth_rank(time_range=tr))

    assert captured[0]["statistics_approach"] == ["max"]  # 分析型方法默认注入
    assert captured[0]["instance_ids"] == ["eip-a", "eip-b"]
    assert "start_timestring" in captured[0]["time_range"]
    assert {"query_bandwidth", "previous_day_bandwidth", "bandwidth_delta"} <= set(rank.columns)
    assert rank.iloc[0]["AllocationId"] == "eip-b"  # 降序
    assert len(captured) == 2  # 昨日同比第二次 fetch


def test_aliyun_rank_explicit_last(monkeypatch):
    tr = get_time_range(start_offset_minutes=5, print_time_range=False)
    ali = AliEIP("ak", "sk")
    ali.instance_info = pd.DataFrame({"AllocationId": ["eip-a", "eip-b"],
                                      "RegionId": ["cn-hangzhou"] * 2})
    captured = []

    def fake_fetch(**kwargs):
        captured.append(kwargs)
        stat = kwargs["statistics_approach"][0]
        col = f'{kwargs["rename_field_name"]}_{stat}'
        return pd.DataFrame({"instanceId": ["eip-a", "eip-b"], col: [1.0, 5.0]})

    async def fake_qbi(return_raw=False, input_df=None, **kw):
        return input_df

    monkeypatch.setattr(ali, "fetch_metric_data", fake_fetch)
    monkeypatch.setattr(ali, "query_binded_info", fake_qbi)
    asyncio.run(ali.get_eip_bandwidth_rank(time_range=tr, statistics_approach=["last"]))
    assert captured[0]["statistics_approach"] == ["last"]
    assert "net_tx.rate_last" in ali.instance_data.columns  # 列名取 statistics_approach[0]


def test_hwyun_rank_offline(monkeypatch):
    tr = get_time_range(start_offset_minutes=5, print_time_range=False)
    hw = HWGEIP("ak", "sk")
    hw.instance_info = pd.DataFrame({"id": ["g-1", "g-2"], "name": ["a", "b"]})
    captured = []

    def fake_fetch(**kwargs):
        captured.append(kwargs)
        stat = kwargs["statistics_approach"][0]
        col = f'{kwargs["rename_field_name"]}_{stat}'
        return pd.DataFrame({"geip_global_eip_id": ["g-1", "g-2"], col: [3.0, 9.0]})

    monkeypatch.setattr(hw, "extract_associate_instance_info", lambda: None)
    monkeypatch.setattr(hw, "fetch_metric_data", fake_fetch)
    monkeypatch.setattr(hw, "query_binded_info",
                        lambda return_raw=False, input_df=None, **kw: input_df)
    rank = hw.get_eip_bandwidth_rank(time_range=tr, statistics_approach=["last"])

    assert captured[0]["instance_ids"] == ["g-1", "g-2"]
    assert captured[0]["native_filter"] == "max"
    assert captured[0]["group_by"] == "geip_global_eip_id"
    assert "start_timestring" in captured[0]["time_range"]
    assert "upstream_bandwidth_last" in hw.instance_data.columns
    assert rank.iloc[0]["id"] == "g-2"  # 降序


def test_volc_rank_source_no_legacy_names():
    """火山 rank 源码级检查（功能测试需大量 mock，按原验证脚本略过）"""
    src_path = Path(__file__).resolve().parents[2] / "cloudinstancehandler" / "volcengine" / "VPC.py"
    src = src_path.read_text(encoding="utf-8")
    rank_src = src[src.index("async def get_eip_bandwidth_rank"):]
    tail = rank_src.find("\n    async def ", 10)
    rank_src = rank_src[:tail] if tail != -1 else rank_src
    assert not re.search(r"time_dict|groupby=|display_metric_name", rank_src)
    assert "f'{metric_name}_{sort_stat}'" in rank_src
