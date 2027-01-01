# cloudinstacehandler/aliyun/AliyunInstance.py
import json,time

from cloudinstancehandler.common.funcs import *
from cloudinstancehandler.common.BasicDataFrame import *
from cloudinstancehandler.common.deprecated import deprecated_alias, remap_legacy_kwargs

from alibabacloud_tea_util import models as util_models
from alibabacloud_tea_util.client import Client as UtilClient

from alibabacloud_tea_openapi import models as open_api_models
from alibabacloud_cms20190101.client import Client as CmsClient
from alibabacloud_cms20190101 import models as cms_models

class AliyunInstance(BasicDataFrame):
    """阿里云基类。指标查询已迁 Tea 系 alibabacloud_cms20190101（老 aliyun-python-sdk-core/cms 已弃用移除）：
    方法签名、同步性质、批次切分、返回结构与老实现保持一致，调用方无感。"""

    def __init__(self,access_key,secret_key)-> None:
        super().__init__()
        self.instance_type = self.__class__.__name__
        self.access_key = access_key
        self.secret_key = secret_key
        self.namespace:str = None
        self.product_category = None
        # 仅用于单一维度查询，如实例ID（多维度场景由调用方构造 dimensions_df，见 BasicDataFrame 预留桩）
        self.dimension_name:str = 'instanceId'
        self.csp_name = 'Aliyun'
        self.runtime = util_models.RuntimeOptions()

    @staticmethod
    def _extract_sdk_error(e: Exception) -> dict:
        """Tea 系异常提取：TeaException 携带 code/message/data（statusCode/RequestId 在 data 内）"""
        data = getattr(e, "data", None) or {}
        status = getattr(e, "statusCode", None) or data.get("statusCode")
        return {"status": status,
                "code": getattr(e, "code", None),
                "message": getattr(e, "message", None) or str(e),
                "request_id": data.get("RequestId") or getattr(e, "request_id", None)}

    def _create_cms_client(self, region_id: str) -> CmsClient:
        """创建 CMS Tea 客户端（endpoint 按接入地域拼装，同 aliyun/CMS.py 模式；
        老 AcsClient 按 region 自动解析 endpoint，Tea 需显式指定）"""
        config = open_api_models.Config(
            access_key_id=self.access_key,
            access_key_secret=self.secret_key,
            endpoint=f"metrics.{region_id}.aliyuncs.com",
        )
        return CmsClient(config)

    def fetch_metric_data(self,instance_ids:list,metric_name:str,time_range:dict,period:str='300',region_id:str='cn-hangzhou',dimensions_df:pd.DataFrame=None,page_size:int=50,field_name='Maximum',statistics_approach:list=None,group_by=None,rename_field_name=None,sleep_time=0) -> pd.DataFrame:
        """
        从阿里云云监控获取指定实例的指标数据（DescribeMetricList），并可选进行二次聚合统计。
        多云统一的主指标查询方法（四云同名同签名；火山云为 async）。
        支持跳过统计（返回原始数据）、单列统计、多方法聚合等灵活用法。

        Args:
            instance_ids (list): 实例 ID 列表，如 ['i-abc123', 'i-def456']，根据 instance_ids 和 self.dimension_name 自动生成查询维度。
                                与 dimensions_df 二选一；若已提供 dimensions_df，则此参数仅作 fallback。
            metric_name (str): 指标名称，如 'CPUUtilization'。请参考官方文档确认可用指标：
                            https://cms.console.aliyun.com/metric-meta/acs_ecs_dashboard/ecs
            time_range (dict): 时间范围字典，使用 get_time_range 函数生成。
            period (str): 统计周期（秒字符串），默认 '300'（5分钟）。阿里云支持 60/300/900 等。
            region_id (str): 地域 ID，默认 'cn-hangzhou'。
            dimensions_df (pd.DataFrame, optional): 自定义维度数据，在需要获取多维度数据时使用，在单一维度时也推荐使用。
                                                与 instance_ids 二选一。默认 None。
            page_size (int): 每批次查询的维度数量（阿里云限制最大 50），默认 50。
            field_name (str): 原始数据中用于统计的数值列名，默认 'Maximum'。
                            若该列不存在，函数会自动尝试从 ["Value", "Maximum", "Minimum", "Average", "Sum"] 中匹配第一个存在的列。
                            若为None或空字符串，则跳过统计，返回原始数据。
            statistics_approach (list, optional): 统计方法列表。统一契约（四云一致）：
                                                - None（默认）或 []（空列表）→ 不做统计，返回原始数据（fetch 名实相符）
                                                - 支持方法: ['last', 'max', 'min', 'avg', 'max_95', 'sum'] 或 ['all']
                                                    （合法集合唯一权威在 BasicDataFrame.statistic_metric_data，非法值抛 ValueError）
            group_by (str): 分组字段，如 'instanceId'、'Timestamp' 等。仅在 statistics_approach 非空时生效。
                            缺省 → 按维度列（self.dimension_name）分组；'auto' → 除统计列/时间戳列外全列推断。
                            若 statistics_approach 为 [] 或 None，此参数被忽略。
            rename_field_name (str, optional): 重命名统计结果列的名称（可选，默认用 metric_name）。
            sleep_time (float): 批次间休眠时间（秒），用于避免 API 限流，默认 0。

        Returns:
            pd.DataFrame: 结构取决于是否执行统计：
                        - 若 statistics_approach 为 []/None → 返回原始监控点（包含 Timestamp, instanceId, Value/Maximum 等列）
                        - 若执行统计 → 返回聚合后结果，列包含 group_by 字段 + 统计结果列（如 {rename_field_name}_max 等）
        """
        duration_time = time_range["end_datetime"] - time_range["start_datetime"]
        if duration_time > datetime.timedelta(days=60) or page_size > 50 or page_size < 1:
            warnings.warn(
                f"Duration time {duration_time} exceeds 60 days limit. This may lead to incomplete data or API failure. ",
                UserWarning,
                stacklevel=2
            )
        if not self.namespace:
            raise ValueError("Namespace is not set. Please set Namespace in the subclass.")

        if dimensions_df is not None and not dimensions_df.empty:
            dimensions_list = dimensions_df.to_dict(orient='records')
        elif instance_ids is not None:
            dimensions_list = [{self.dimension_name: instanceId} for instanceId in instance_ids]
        # elif self.InsInfo:
        #     dimensions_list = self.InsInfo[[ID_Field_Name]].rename({ID_Field_Name: self.dimension_name}).to_dict(orient='records')
        else:
            raise ValueError("Either dimensions_df or instance_ids must be provided.")

        client = self._create_cms_client(region_id)
        request = cms_models.DescribeMetricListRequest(
            namespace=self.namespace,
            metric_name=metric_name,
            period=period,
            start_time=time_range["start_timestring"],
            end_time=time_range["end_timestring"],
        )
        json_data = []
        # Todo: 需要记录日志或者报错
        for idx in range(0, len(dimensions_list),page_size):
            batch_dimensions_list = dimensions_list[idx:idx+page_size]
            # Tea 模型 dimensions 为 JSON 字符串（老 SDK set_Dimensions(list) 内部自动序列化，线上格式一致）
            request.dimensions = json.dumps(batch_dimensions_list)
            response = client.describe_metric_list_with_options(request, self.runtime)
            data_clip = json.loads(response.body.datapoints or '[]')
            json_data.extend(data_clip)
            time.sleep(sleep_time)

        if not json_data:
            print("Not found any data for the specified instance and metric.")
            return pd.DataFrame()

        df_data = pd.DataFrame(json_data)
        # if not df_data.empty:
        #     df_data.sort_values(by=['Timestamp'],inplace=True)
        self.metric_data = df_data

        # 根据阿里云的云监控表查询，查看具体支持哪些数据列;目前BasicDataFrame.statistic_metric_data()仅支持单个数据列的二次统计，后续可考虑支持多列.
        if statistics_approach and field_name:
            rename_field_name = rename_field_name or metric_name
            group_by = group_by or self.dimension_name
            Allowed_Field_Name = ["Value","Maximum","Minimum","Average","Sum"]
            df_data_columns_set = set(df_data.columns)
            if field_name not in df_data_columns_set:
                for stat in Allowed_Field_Name:
                    if stat in df_data_columns_set:
                        field_name = stat
                        break
            if 'Timestamp' in df_data.columns:
                df_data.sort_values(by='Timestamp', inplace=True)
            df_data = self.statistic_metric_data(field_name=field_name,df_data=df_data,statistics_approach=statistics_approach,group_by=group_by,rename_field_name=rename_field_name)
        return df_data

    def fetch_metric_data_native(self,instance_ids:list,metric_name:str,time_range:dict,period:str="300",region_id:str="cn-hangzhou",dimensions_df:list=None,page_size:int=50,sleep_time=0,express=None) -> pd.DataFrame:
        """
        该方法使用的API：DescribeMetricData，单个 API 的调用次数限制为 10 次/秒

        说明：
            与 DescribeMetricList 不同，该接口官方原生支持统计功能（即Dimension={"instanceId": "i-abcdefgh12****"}），将该账号下的所有监控数据进行聚合统计
            介于 CloudInstanceHandler 支持了更丰富的统计功能，所以在非特殊情况下，建议优先使用 fetch_metric_data 方法即可；
            本方法 fetch_metric_data_native 仅作为补充使用，且不再支持二次统计功能，不过仍然可以通过手动调用 self.statistic_metric_data 方法进行二次统计）
        """
        duration_time = time_range["end_datetime"] - time_range["start_datetime"]
        if duration_time > datetime.timedelta(days=60) or page_size > 50 or page_size < 1:
            warnings.warn(
                f"Duration time {duration_time} exceeds 60 days limit. This may lead to incomplete data or API failure. ",
                UserWarning,
                stacklevel=2
            )
        if not self.namespace:
            raise ValueError("Namespace is not set. Please set Namespace in the subclass.")

        if dimensions_df is not None and not dimensions_df.empty:
            dimensions_list = dimensions_df.to_dict(orient='records')
        elif instance_ids is not None:
            dimensions_list = [{self.dimension_name: instanceId} for instanceId in instance_ids]
        # elif self.InsInfo:
        #     dimensions_list = self.InsInfo[[ID_Field_Name]].rename({ID_Field_Name: self.dimension_name}).to_dict(orient='records')
        else:
            raise ValueError("Either dimensions_df or instance_ids must be provided.")

        client = self._create_cms_client(region_id)
        request = cms_models.DescribeMetricDataRequest(
            namespace=self.namespace,
            metric_name=metric_name,
            period=period,
            start_time=time_range["start_timestring"],
            end_time=time_range["end_timestring"],
        )
        if express is None:
            # 默认 express 原样保留老实现写法（dimension_name 不带引号的怪癖 API 容忍，改动会引入行为差异）
            request.express = f'{{"groupby":[{self.dimension_name},"timestamp"]}}'
        # 阿里云接口最新不止支持到1440，后续有需求再编写分页查询，参考 generate_timestamps()

        json_data = []
        for idx in range(0, len(dimensions_list),page_size):
            batch_dimensions_list = dimensions_list[idx:idx+page_size]
            request.dimensions = json.dumps(batch_dimensions_list)
            response = client.describe_metric_data_with_options(request, self.runtime)
            data_clip = json.loads(response.body.datapoints or '[]')
            json_data.extend(data_clip)
            time.sleep(sleep_time)

        if not json_data:
            print("Not found any data for the specified instance and metric.")
            return pd.DataFrame()

        df_data = pd.DataFrame(json_data)
        # if not df_data.empty:
        #     df_data.sort_values(by=['Timestamp'],inplace=True)
        self.metric_data = df_data
        return df_data

    def get_metric_last_next_token(self,region_id,metric_name,period="60",dimensions_df:list=None,instance_ids:list=None,time_range=None,rename_field_name=None,page_size=50,express=None) -> pd.DataFrame:
        """
        获取指标最新值（DescribeMetricLast，NextToken 分页拉全）。

        注：原实现 while(NextToken) 循环体内未重新发起请求、NextToken 永不更新，
        NextToken 非空时会死循环并重复 extend 相同数据，已修复（循环内重新 do_action 并刷新 NextToken）。
        """
        if rename_field_name is None:
            rename_field_name = metric_name
        client = self._create_cms_client(region_id)
        request = cms_models.DescribeMetricLastRequest(
            namespace=self.namespace,
            metric_name=metric_name,
            period=period,
            start_time=time_range["start_timestring"],
            end_time=time_range["end_timestring"],
            length="1000",
        )
        if express is None:
            request.express = f'{{"groupby":[{self.dimension_name},"timestamp"]}}'

        if dimensions_df is not None and not dimensions_df.empty:
            dimensions_list = dimensions_df.to_dict(orient='records')
        elif instance_ids is not None:
            dimensions_list = [{self.dimension_name: instanceId} for instanceId in instance_ids]
        # elif self.InsInfo:
        #     dimensions_list = self.InsInfo[[ID_Field_Name]].rename({ID_Field_Name: self.dimension_name}).to_dict(orient='records')
        else:
            raise ValueError("Either dimensions_df or instance_ids must be provided.")

        json_data = []
        request.dimensions = json.dumps(dimensions_list)
        response = client.describe_metric_last_with_options(request, self.runtime)
        body = response.body
        # Tea from_map 不做类型转换，Success 可能为 bool 或 str（与 CMS Code '200' 同根因），str 兼容判断
        if str(body.success).lower() == 'true':
            data_clip = json.loads(body.datapoints or '[]')
            json_data.extend(data_clip)
            next_token = body.next_token
            while next_token:
                # 每轮必须携带 NextToken 重新发起请求，并从新响应中刷新 NextToken，否则死循环
                request.next_token = next_token
                response = client.describe_metric_last_with_options(request, self.runtime)
                body = response.body
                data_clip = json.loads(body.datapoints or '[]')
                json_data.extend(data_clip)
                next_token = body.next_token
        else:
            pprint(body.to_map())
            print("Failed to obtain the data point! Return a empty dataframe!")
        if not json_data:
            print("Not found any data for the specified instance and metric.")
            return pd.DataFrame()
        df_data = pd.DataFrame(json_data)
        df_data.rename(columns={col: f'{rename_field_name}_{col}' for col in df_data.columns if col not in ['instanceId','timestamp','userId']}, inplace=True)
        return df_data

    # ==================== 已废弃的兼容别名 ==================== #
    # 老方法名 + 老参数名（TimeDict / instance_list 等）通过以下别名仍可正常工作，
    # 但会触发 DeprecationWarning。别名桩内联完成老参数名映射，并保留老签名的默认行为，
    # 请迁移至 fetch_metric_data / fetch_metric_data_native 及新参数名，别名将在未来版本中移除。

    @deprecated_alias("fetch_metric_data")
    def get_metric_list(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 fetch_metric_data（此处保留老签名默认统计行为 ['max']）"""
        kwargs = remap_legacy_kwargs(
            kwargs,
            {"TimeDict": "time_range", "instance_list": "instance_ids"},
            defaults={"statistics_approach": ["max"]},
        )
        return self.fetch_metric_data(*args, **kwargs)

    @deprecated_alias("fetch_metric_data_native")
    def get_metric_data(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 fetch_metric_data_native（阿里云历史上 get_metric_data 即 DescribeMetricData 原生聚合）"""
        kwargs = remap_legacy_kwargs(kwargs, {"TimeDict": "time_range", "instance_list": "instance_ids"})
        return self.fetch_metric_data_native(*args, **kwargs)

    @deprecated_alias("get_metric_last_next_token")
    def getMetricLast_NextToken(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 get_metric_last_next_token"""
        kwargs = remap_legacy_kwargs(kwargs, {"TimeDict": "time_range", "instance_list": "instance_ids", "Period": "period"})
        return self.get_metric_last_next_token(*args, **kwargs)

    # camelCase 老名转发到上面对应的 snake_case 别名桩，自动继承参数映射与默认行为注入
    @deprecated_alias("get_metric_list")
    def getMetricList(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 fetch_metric_data"""
        return self.get_metric_list(*args, **kwargs)

    @deprecated_alias("get_metric_data")
    def getMetricData(self, *args, **kwargs):  # noqa: N802
        """[已废弃别名] 请改用 fetch_metric_data_native"""
        return self.get_metric_data(*args, **kwargs)

    # 子类自行实现适配
    # def getInsInfo():

    #     pass

    # def getInsData():
    #     pass

# 待办：需要优化，以最大长度为参数，生成时间戳
# def generate_timestamps(start_timestamp, end_timestamp, period, max_length, instance_count):
#     pass
#     generate_timestamps函数用于生成分页查询的时间戳，以下代码由老通义千问生成，仅作参考，后续会完善
#     total_query_range = end_timestamp - start_timestamp
#     query_range_per_instance = (max_length // instance_count) * period
#     page_count = -(-total_query_range // query_range_per_instance)  # 向上取整

#     timestamps = []
#     current_start = start_timestamp
#     for _ in range(page_count):
#         current_end = min(current_start + query_range_per_instance, end_timestamp)
#         timestamps.append((current_start, current_end))
#         current_start = current_end

#     return timestamps

#     # 示例参数
#     start_timestamp = int(datetime.datetime(2023, 10, 1, 0, 0, 0).timestamp())
#     end_timestamp = int(datetime.datetime(2023, 10, 2, 0, 0, 0).timestamp())
#     period = 300  # 5 minutes
#     max_length = 1440
#     instance_count = 50

#     # 生成分页查询的时间戳
#     timestamps = generate_timestamps(start_timestamp, end_timestamp, period, max_length, instance_count)

#     # 打印分页查询的时间戳
#     for i, (start, end) in enumerate(timestamps):
#         print(f"Page {i+1}: Start Timestamp: {start}, End Timestamp: {end}")
