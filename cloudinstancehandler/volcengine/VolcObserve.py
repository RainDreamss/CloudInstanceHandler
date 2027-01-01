# coding: utf-8

import asyncio
from typing import Any, Dict, List, Optional

import pandas as pd

from cloudinstancehandler.volcengine.VolcInstance import VolcInstance
from cloudinstancehandler.common.deprecated import deprecated_alias

import volcenginesdkcore
import volcenginesdkvolcobserve


class OBServer(VolcInstance):
    """
    火山云可观测平台（VolcObserve）告警规则

    重构要点（原 volcinsdatahandler.OBServer）：
    - getRules → fetch_rules → fetch_alarm_rules（四云统一契约名；异步，page_number 分页）
      注意行为变更：老实现将新数据前插到 InsInfo（concat([df_data, self.InsInfo])），
      现改为与其他模块一致的正常追加（_accumulate_instance_info）
    - expandInsInfo → expand_instance_info → fetch_alarms_associated_resources
      （四云统一契约名；结果存 instance_data，原为 InsData；展开列已由 ResourceID
      统一改名为规范列 resource_id，规则 ID 原生列 id 复制出规范列 alarm_id，
      规范列 alarm_id/resource_id 前置，与其余三云一致）
    """

    def __init__(self, access_key: str, secret_key: str) -> None:
        super().__init__(access_key, secret_key)

    def _create_api_instance(self, region_id: str) -> volcenginesdkvolcobserve.VOLCOBSERVEApi:
        """创建 VolcObserve API 客户端（每请求独立 ApiClient，避免并发下 set_default 全局状态竞争）"""
        configuration = self._create_configuration(region_id)
        return volcenginesdkvolcobserve.VOLCOBSERVEApi(volcenginesdkcore.ApiClient(configuration))

    async def fetch_alarm_rules(
        self,
        rule_name: Optional[str] = None,
        region_id: str = "cn-beijing",
        page_size: int = 100,
        auto_accumulate: bool = True
    ) -> List[Dict[str, Any]]:
        """
        获取告警规则列表（异步，page_number 分页）

        Args:
            rule_name: 规则名称过滤（可选）
            region_id: 发起请求的地域，默认 cn-beijing
            page_size: 每页返回数量
            auto_accumulate: 是否自动累积到 instance_info（追加，行为变更见类 docstring）

        Returns:
            List[Dict[str, Any]]: 原始告警规则记录列表
        """
        api_instance = self._create_api_instance(region_id)
        loop = asyncio.get_running_loop()

        list_rules_request = volcenginesdkvolcobserve.ListRulesRequest()
        list_rules_request.page_size = page_size
        if rule_name:
            list_rules_request.rule_name = rule_name

        raw_records: List[Dict[str, Any]] = []
        page_number = 1
        has_next_page = True

        while has_next_page:
            list_rules_request.page_number = page_number
            try:
                def sync_fetch():
                    response = api_instance.list_rules(list_rules_request)
                    return response.to_dict()

                response_dict = await loop.run_in_executor(None, sync_fetch)
                data = response_dict.get('data') or []
                raw_records.extend(data)
                total_count = response_dict.get('total_count') or 0
                if total_count <= page_number * page_size:
                    has_next_page = False
                else:
                    page_number += 1
            except Exception as e:
                # 统一错误策略：参数级恒上抛（老实现为容错，2.3.0 起对齐四云策略）；其余记日志容错
                self._handle_fetch_error(e, method="fetch_alarm_rules", region_id=region_id)
                break

        if auto_accumulate and raw_records:
            self._accumulate_instance_info(raw_records)

        return raw_records

    def fetch_alarms_associated_resources(self) -> pd.DataFrame:
        """
        对 instance_info 中已累积的告警规则逐资源展开，合并为分析表（存入 self.instance_data）

        四云统一契约方法名（华为云 CES / 阿里云 CMS / 腾讯云 Monitor 同名）。
        提取规则 original_dimensions 字段中的 ResourceID 列表并 explode 为逐资源行，
        展开列统一改名为规范列 resource_id；规则 ID 原生列 id 另复制出规范列 alarm_id
        （与其余三云一致，跨云可按同名列直接 join）。

        Returns:
            pd.DataFrame: 规则×资源展开表（每行一个"规则-资源"对；规范列
            alarm_id/resource_id 前置，原生 id 列保留；无关联资源的规则展开后
            resource_id 为 NaN，语义同阿里/腾讯的 scope='ALL' 形态）
        """
        if self.instance_info.empty:
            print("[Info] instance_info is empty. Please call fetch_alarm_rules first.")
            return pd.DataFrame()
        if "id" not in self.instance_info.columns:
            raise ValueError(
                "instance_info 缺少 id 列，请先经 fetch_alarm_rules 累积可观测告警规则"
            )

        df = self.instance_info.copy()
        df['original_dimensions'] = df['original_dimensions'].apply(
            lambda x: {} if pd.isna(x) else x
        )
        df['resource_id'] = df['original_dimensions'].apply(
            lambda x: x.get('ResourceID', []) if isinstance(x, dict) else []
        )
        df_exploded = df.explode('resource_id').reset_index(drop=True)
        # 规范列 alarm_id：由规则 ID 原生列 id 复制（保留 id 列，对齐阿里保留 RuleId / 腾讯保留 PolicyId 约定）
        df_exploded['alarm_id'] = df_exploded['id']
        # 统一规范列前置（对齐阿里云 CMS / 华为云 CES 列序约定；华为/火山规则无 ALL 绑定形态，无 scope 列）
        unified_cols = ["alarm_id", "resource_id"]
        df_exploded = df_exploded[unified_cols + [c for c in df_exploded.columns if c not in unified_cols]]
        self.instance_data = df_exploded
        return df_exploded

    # ==================== 已废弃的兼容别名 ==================== #

    @deprecated_alias("fetch_alarm_rules")
    async def fetch_rules(self, *args, **kwargs):
        """[已废弃别名] 请改用 fetch_alarm_rules（签名不变）"""
        return await self.fetch_alarm_rules(*args, **kwargs)

    @deprecated_alias("fetch_alarms_associated_resources")
    def expand_instance_info(self, *args, **kwargs):
        """[已废弃别名] 请改用 fetch_alarms_associated_resources（注意：展开列已由 ResourceID 改名为 resource_id）"""
        return self.fetch_alarms_associated_resources(*args, **kwargs)
