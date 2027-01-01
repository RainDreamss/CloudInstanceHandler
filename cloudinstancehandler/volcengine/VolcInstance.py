# coding: utf-8

import asyncio
import json
import logging
import warnings
from typing import List, Dict, Any, Optional
from pprint import pprint
import pandas as pd

from cloudinstancehandler.common.funcs import get_time_range
from cloudinstancehandler.common.BasicDataFrame import BasicDataFrame
from cloudinstancehandler.common.exceptions import CIDError, ALWAYS_RAISE
from cloudinstancehandler.common.deprecated import deprecated_alias, remap_legacy_kwargs

import volcenginesdkcore
import volcenginesdkvolcobserve
from volcenginesdkcore.rest import ApiException


class VolcInstance(BasicDataFrame):
    """
    火山云实例基类

    参考 AliyunInstance 设计范式统一重构
    """
    def __init__(self, access_key: str, secret_key: str) -> None:
        super().__init__()
        self.instance_type = self.__class__.__name__
        self.access_key = access_key
        self.secret_key = secret_key
        self.namespace: str = None
        self.sub_namespace: str = None
        self.dimension_name: str = "ResourceID"
        self.csp_name = "VolcEngine"

    @staticmethod
    def _extract_sdk_error(e: Exception) -> dict:
        """火山 SDK 异常提取：ApiException 携带 status/reason/body；
        业务错误码与 RequestId 在 body JSON 的 ResponseMetadata 内（如 ServiceNotEnabled）"""
        code = message = request_id = None
        body = getattr(e, "body", None)
        if body:
            try:
                meta = (json.loads(body) or {}).get("ResponseMetadata") or {}
                err = meta.get("Error") or {}
                code, message = err.get("Code"), err.get("Message")
                request_id = meta.get("RequestId")
            except (TypeError, ValueError):
                pass
        return {"status": getattr(e, "status", None),
                "code": code,
                "message": message or getattr(e, "reason", None) or str(e),
                "request_id": request_id}

    def _create_configuration(self, region_id: str = "cn-shanghai") -> volcenginesdkcore.Configuration:
        """
        创建火山云配置对象
        """
        configuration = volcenginesdkcore.Configuration()
        configuration.ak = self.access_key
        configuration.sk = self.secret_key
        configuration.region = region_id
        return configuration

    @staticmethod
    def _normalize_period(period) -> str:
        """
        period 统一入口为秒（'300'/300），火山云 API 使用带单位格式（'5m'/'1m'/'1h'），此处自动转换；
        已带单位（s/m/h/d 结尾）的写法原样透传，保证老调用（如 period='1m'）不破坏。
        """
        if isinstance(period, (int, float)) or (isinstance(period, str) and str(period).isdigit()):
            seconds = int(period)
            if seconds % 3600 == 0:
                return f"{seconds // 3600}h"
            if seconds % 60 == 0:
                return f"{seconds // 60}m"
            return f"{seconds}s"
        return str(period)

    async def fetch_metric_data(
        self,
        instance_ids: List[str],
        metric_name: str,
        time_range: Dict,
        period: str = "300",
        region_id: str = "cn-shanghai",
        dimensions_df: pd.DataFrame = None,
        page_size: int = 200,
        field_name: str = "value",
        statistics_approach: Optional[List[str]] = None,
        group_by: str = None,
        rename_field_name: str = None,
    ) -> pd.DataFrame:
        """
        从火山云监控获取指标数据（异步并发）。
        多云统一的主指标查询方法（四云同名同签名；火山云为 async）。

        Args:
            instance_ids: 实例ID列表（与 dimensions_df 二选一）
            metric_name: 指标名称
            time_range: 时间范围字典（使用 get_time_range 生成）
            period: 统计周期，统一为秒字符串（默认 "300"，内部自动转换为火山云 "5m" 风格；带单位写法如 "1m" 原样透传）
            region_id: 地域ID
            dimensions_df: 自定义多维度数据表（DataFrame，每行一个维度组合，列名=维度名，
                对齐华为云/阿里云语义）；缺省时按 instance_ids + self.dimension_name 构造单维度。
                多维度场景建议显式传 group_by（默认维度列可能不在结果表中）
            page_size: 每批次查询数量（火山云并发受 Semaphore(10) 控制）
            field_name: 原始数据中用于统计的数值列名（火山云返回列固定为 'value'）；None/空 → 跳过统计
            statistics_approach: 统计方法列表。统一契约（四云一致）：
                - None（默认）或 []（空列表）→ 不做统计，返回原始数据（fetch 名实相符）
                - 支持方法: ['last', 'max', 'min', 'avg', 'max_95', 'sum'] 或 ['all']
                    （合法集合唯一权威在 BasicDataFrame.statistic_metric_data，非法值抛 ValueError）
                - 老写法 ['raw'] 在入口翻译为跳过统计并发 DeprecationWarning（一个版本后移除）
            group_by: 分组字段。缺省 → 按维度列（self.dimension_name，默认 'ResourceID'）分组；
                'auto' → 除统计列/时间戳列外全列推断；'timestamp' → 按时间分组
            rename_field_name: 重命名统计结果列的名称（可选，默认用 metric_name；老名 display_metric_name）

        Returns:
            pd.DataFrame: 指标数据（原始点或聚合统计结果）
        """
        # 构造维度数据：优先 dimensions_df（多维度，每行一个维度组合，对齐华为/阿里），
        # 否则按 instance_ids 单维度
        if dimensions_df is not None and not dimensions_df.empty:
            dimension_records = dimensions_df.to_dict(orient='records')
        elif instance_ids is not None:
            dimension_records = [{self.dimension_name: instance_id} for instance_id in instance_ids]
        else:
            raise ValueError("Either dimensions_df or instance_ids must be provided.")

        # 'raw' 为老写法：入口层翻译为跳过统计，不进 statistic_metric_data 的合法集合
        if statistics_approach and 'raw' in statistics_approach:
            warnings.warn(
                "statistics_approach 中的 'raw' 已废弃，请改用 statistics_approach=None 或 [] 表示跳过统计（返回原始数据）。",
                DeprecationWarning,
                stacklevel=2
            )
            statistics_approach = None

        # 老 groupby='ResourceID' 宽容映射到当前维度列
        if group_by == "ResourceID":
            group_by = self.dimension_name

        if rename_field_name is None:
            rename_field_name = metric_name

        period = self._normalize_period(period)

        # 火山云SDK不支持原生async，使用run_in_executor包装
        loop = asyncio.get_running_loop()

        async def _fetch_batch(batch_records: List[Dict[str, Any]], sem: asyncio.Semaphore) -> pd.DataFrame:
            async with sem:
                def sync_fetch():
                    try:
                        instances = [
                            volcenginesdkvolcobserve.InstanceForGetMetricDataInput(
                                dimensions=[
                                    volcenginesdkvolcobserve.DimensionForGetMetricDataInput(
                                        name=str(name),
                                        value=str(value),
                                    )
                                    for name, value in record.items()
                                ]
                            )
                            for record in batch_records
                        ]

                        configuration = self._create_configuration(region_id)
                        api_instance = volcenginesdkvolcobserve.VOLCOBSERVEApi(
                            volcenginesdkcore.ApiClient(configuration)
                        )
                        response = api_instance.get_metric_data(
                            volcenginesdkvolcobserve.GetMetricDataRequest(
                                start_time=time_range['start_timestamp'],
                                end_time=time_range['end_timestamp'],
                                period=period,
                                namespace=self.namespace,
                                sub_namespace=self.sub_namespace,
                                metric_name=metric_name,
                                instances=instances
                            )
                        )
                        return response.to_dict()
                    except ApiException as e:
                        # 统一错误策略：参数级/服务未开通恒上抛（经 executor→gather 传递后由结果循环重抛）；
                        # 其余非 strict 记日志容错返回 None（该批次返回空），strict 上抛
                        self._handle_fetch_error(e, method="fetch_metric_data", region_id=region_id)
                        return None

                response_json = await loop.run_in_executor(None, sync_fetch)
                if not response_json or not response_json.get('data'):
                    return pd.DataFrame()

                df_data = pd.DataFrame()
                for ins_data in response_json['data'].get('metric_data_results', []):
                    df_tmp = pd.DataFrame(ins_data.get('data_points', []))
                    for dimension in ins_data.get('dimensions', []):
                        df_tmp[dimension.get('name')] = dimension.get('value')
                    df_data = pd.concat([df_data, df_tmp])

                return df_data

        # 并发查询
        semaphore = asyncio.Semaphore(10)
        batches = [dimension_records[i:i+page_size] for i in range(0, len(dimension_records), page_size)]
        tasks = [_fetch_batch(batch, semaphore) for batch in batches]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        df_combined = pd.DataFrame()
        for result in results:
            if isinstance(result, CIDError):
                # gather 会捕获批次助手抛出的 CID* 异常：参数级/服务未开通恒上抛（穿透并发），
                # strict 时全上抛；非 strict 防御分支（理论上助手已容错不会到这）
                if isinstance(result, ALWAYS_RAISE) or self.strict:
                    raise result
                logging.getLogger(f"cid.{self.csp_name}.{self.instance_type}").warning(
                    "[Error] batch task error: %s", result)
            elif isinstance(result, pd.DataFrame) and not result.empty:
                df_combined = pd.concat([df_combined, result], ignore_index=True)
            elif isinstance(result, Exception):
                print(f"[Error] Unexpected task error: {result}")

        # 空数据保护：无数据时不覆盖 self.metric_data，直接返回空表
        if df_combined.empty:
            print("[Info] No data found for the specified instances and metric.")
            return df_combined

        self.metric_data = df_combined

        # 二次统计（统一契约：None/[] → 返回原始数据）；实现与其他云一致，统一走 statistic_metric_data
        if statistics_approach and field_name:
            # 确保按时间排序（用于 last 统计；老内联实现缺失此步，'last' 结果可能非最新值）
            if 'timestamp' in df_combined.columns:
                df_combined.sort_values(by='timestamp', inplace=True)
            group_by = group_by or self.dimension_name
            df_combined = self.statistic_metric_data(
                field_name=field_name,
                df_data=df_combined,
                statistics_approach=statistics_approach,
                group_by=group_by,
                rename_field_name=rename_field_name,
            )

        return df_combined

    # ==================== 已废弃的兼容别名 ==================== #
    # 老方法名 + 老参数名（time_dict / instance_id_list / groupby / display_metric_name）
    # 通过以下别名仍可正常工作，但会触发 DeprecationWarning。别名桩内联完成老参数名映射，
    # 并保留老签名的默认行为，请迁移至 fetch_metric_data 及新参数名，别名将在未来版本中移除。

    @deprecated_alias("fetch_metric_data")
    async def get_metric_data(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 fetch_metric_data（此处保留老签名默认统计行为 ['max']）"""
        kwargs = remap_legacy_kwargs(
            kwargs,
            {
                "time_dict": "time_range",
                "instance_id_list": "instance_ids",
                "groupby": "group_by",
                "display_metric_name": "rename_field_name",
            },
            defaults={"statistics_approach": ["max"]},  # 老签名默认 ['max']
        )
        return await self.fetch_metric_data(*args, **kwargs)
