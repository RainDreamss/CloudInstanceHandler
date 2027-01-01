# coding: utf-8
"""
CID 统一异常族与错误分类（错误上报统一化 common 层）。

设计要点：
- 异常类云无关：错误类别跨云通用，SDK 差异收敛到各云基类的 _extract_sdk_error 提取器
  （新增产品模块零错误处理代码；新增一朵云只需一个提取器）
- 结构化上下文随异常对象携带（cloud/module/method/code/request_id/region_id），
  strict 模式下异常对象即错误记录，不维护平行台账
- classify_error 为唯一分类点：参数级/服务未开通恒上抛（重试无意义，静默空结果会误导调用方）；
  其余类别由 strict 开关决定上抛或容错
- 库日志最佳实践：CID 只发记录不配置 handler（下方 NullHandler 仅防 No handlers 警告），
  下游既有 logging 体系经层级传播自动接收；未配置时 WARNING+ 经 logging.lastResort 可见
"""
import logging
from typing import Any, Dict, Optional

logging.getLogger("cid").addHandler(logging.NullHandler())


class CIDError(Exception):
    """CID 统一异常基类：携带结构化上下文，原始 SDK 异常保留在 original（__cause__ 亦链接）"""
    error_type = "unknown"

    def __init__(self, message: str, *, cloud: str = None, module: str = None,
                 method: str = None, code: str = None, request_id: str = None,
                 region_id: str = None, original: Exception = None) -> None:
        super().__init__(message)
        self.message = message
        self.cloud = cloud
        self.module = module
        self.method = method
        self.code = code
        self.request_id = request_id
        self.region_id = region_id
        self.original = original

    def to_dict(self) -> Dict[str, Any]:
        """结构化记录（供日志 extra / 下游落库）"""
        return {"error_type": self.error_type, "message": self.message,
                "cloud": self.cloud, "module": self.module, "method": self.method,
                "code": self.code, "request_id": self.request_id, "region_id": self.region_id}


class CIDParameterError(CIDError):
    """参数级错误（HTTP 400 / MissingParameter / InvalidParameter）：恒上抛"""
    error_type = "parameter"


class CIDServiceNotEnabledError(CIDError):
    """依赖服务未开通（如资源中心 ServiceNotEnabled）：恒上抛，需调用方先开通"""
    error_type = "service_not_enabled"


class CIDPermissionError(CIDError):
    """权限类错误（401/403 / AuthFailure / AccessDenied / ImplicitDeny）"""
    error_type = "permission"


class CIDRateLimitError(CIDError):
    """限流类错误（429 / Throttling / RequestLimitExceeded）"""
    error_type = "rate_limit"


class CIDNetworkError(CIDError):
    """网络/连接类错误（无 HTTP 状态且无业务错误码）"""
    error_type = "network"


class CIDServerError(CIDError):
    """服务端错误（5xx）"""
    error_type = "server"


class CIDBusinessError(CIDError):
    """HTTP 成功但业务码失败（如 Tea 响应 Code 非 200）"""
    error_type = "business"


# 恒上抛类别（与 strict 无关）：重试无意义，且静默空结果正是错误上报要根治的误导源
ALWAYS_RAISE = (CIDParameterError, CIDServiceNotEnabledError)


def classify_error(status: Optional[int], code: Any, message: Any) -> type:
    """唯一分类点：(status, code, message) → CID* 异常类。

    status 可能为 None（腾讯 SDK 异常无 HTTP 状态、网络异常无响应）；
    code/message 可能为 None。分类优先级：服务未开通 > 参数级 > 权限 > 限流 > 5xx > 业务码 > 未知。
    网络类不在此判定（无状态无码也可能是程序意外错误，不能一律标 network）：
    由 _handle_fetch_error 按异常类型（ConnectionError/TimeoutError/OSError）识别。
    """
    code_s = str(code or "")
    text = f"{code_s} {message or ''}"

    # 服务未开通优先于 400 判定（火山 ServiceNotEnabled 以 HTTP 400 返回）
    if "ServiceNotEnabled" in text or "NotEnabled" in code_s:
        return CIDServiceNotEnabledError
    if status == 400 or "MissingParameter" in code_s or "InvalidParameter" in code_s:
        return CIDParameterError
    if status in (401, 403) or any(k in code_s for k in
                                   ("AuthFailure", "Unauthorized", "AccessDenied", "ImplicitDeny", "Forbidden")):
        return CIDPermissionError
    if status == 429 or any(k in code_s for k in
                            ("Throttling", "RequestLimitExceeded", "TooManyRequests", "RequestThrottled")):
        return CIDRateLimitError
    if isinstance(status, int) and 500 <= status < 600:
        return CIDServerError
    if status == 200 and code_s and code_s not in ("200", "0", "OK", "Success"):
        return CIDBusinessError
    return CIDError
