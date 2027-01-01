# tests/volcengine/test_observe.py
"""火山云 OBServer mock 层测试：构造规则记录验证规则×资源展开纯逻辑（零网络、假凭证）。

覆盖：规范列 alarm_id（复制自原生 id）/resource_id 前置、原生 id 列保留、
ResourceID 列表 explode 逐行对应、无关联资源（ALL 形态）resource_id NaN 仍出 alarm_id、
空表 / 缺 id 列守卫、instance_data 回写、废弃别名 expand_instance_info 同产出规范列。
"""
import pandas as pd
import pytest

from cloudinstancehandler.volcengine.VolcObserve import OBServer

FAKE_AK, FAKE_SK = "TEST_FAKE_AK", "TEST_FAKE_SK"


def rule(rid, resource_ids, name="rule-test"):
    """构造伪造 ListRules data 项（对齐 DataForListRulesOutput.to_dict 关键字段）"""
    return {
        "id": rid,
        "rule_name": f"{name}-{rid}",
        "namespace": "volc_ecs",
        "original_dimensions": {"ResourceID": list(resource_ids)},
    }


def make_observe(rules):
    ob = OBServer(FAKE_AK, FAKE_SK)
    ob.instance_info = pd.DataFrame(rules)
    return ob


def test_expand_canonical_columns_front_and_id_kept():
    ob = make_observe([
        rule(1001, ["ins-test-001", "ins-test-002"]),
        rule(1002, ["ins-test-003"]),
    ])
    df = ob.fetch_alarms_associated_resources()

    # 规范列前置（火山无 scope，仅 alarm_id/resource_id）
    assert list(df.columns[:2]) == ["alarm_id", "resource_id"]
    # 原生 id 列保留，alarm_id 为其复制
    assert "id" in df.columns
    assert list(df["alarm_id"]) == list(df["id"])
    # ResourceID explode：2 + 1 = 3 行，alarm_id 逐行对应到所属规则
    assert len(df) == 3
    assert list(df["alarm_id"]) == [1001, 1001, 1002]
    assert list(df["resource_id"]) == ["ins-test-001", "ins-test-002", "ins-test-003"]
    # instance_data 回写为同一对象
    assert ob.instance_data is df


def test_expand_all_form_nan_resource_still_has_alarm_id():
    """无关联资源（ResourceID 空 / original_dimensions 缺失）→ resource_id NaN，alarm_id 仍产出"""
    ob = make_observe([
        rule(2001, []),                                    # ResourceID 空列表 → explode 出单行 NaN
        {"id": 2002, "rule_name": "rule-test-2002",
         "namespace": "volc_ecs", "original_dimensions": float("nan")},  # original_dimensions 缺失
    ])
    df = ob.fetch_alarms_associated_resources()
    assert list(df.columns[:2]) == ["alarm_id", "resource_id"]
    assert len(df) == 2
    assert list(df["alarm_id"]) == [2001, 2002]
    assert all(pd.isna(r) for r in df["resource_id"])      # 语义同阿里/腾讯 scope='ALL' 形态


def test_expand_guards():
    ob = OBServer(FAKE_AK, FAKE_SK)
    assert ob.fetch_alarms_associated_resources().empty    # instance_info 为空
    ob.instance_info = pd.DataFrame([{"rule_name": "no-id"}])
    with pytest.raises(ValueError):                        # 缺 id 列
        ob.fetch_alarms_associated_resources()


def test_expand_deprecated_alias_yields_canonical_columns():
    """废弃别名 expand_instance_info 与新名同产出规范列 alarm_id/resource_id"""
    ob = make_observe([rule(3001, ["ins-test-009"])])
    with pytest.warns(DeprecationWarning):
        df = ob.expand_instance_info()
    assert list(df.columns[:2]) == ["alarm_id", "resource_id"]
    assert df.iloc[0]["alarm_id"] == 3001
    assert df.iloc[0]["resource_id"] == "ins-test-009"
