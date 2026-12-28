"""
变更文件分层分类模块

功能：根据文件路径模式判断变更文件所属层级和处理策略。
"""

import re

# 层级分类规则：(路径正则, 层级名, 处理策略)
# 处理策略说明：
#   direct       - 直接命中 Facade（FacadeImpl/Facade 本身变更）
#   reverse_lookup - 通过反向索引追踪调用方 Facade
#   name_match   - 按业务域名匹配对应 Facade（Param/DTO）
#   manual       - 影响面不确定，标记为需人工评估
LAYER_RULES = [
    # 测试文件（跳过，不影响生产接口）
    (r"src/test/.*\.java$", "test", "skip"),

    # Facade 层（直接命中）
    # uupt-middle-driver 风格
    (r"provider/facade/.*FacadeImpl\.java$", "facade_impl", "direct"),
    (r"service/api/facade/.*Facade\.java$", "facade_api", "direct"),
    # uupt-driver-driverscore-service 风格（兼容 FacadeImpl 和 Facade，目录可能有拼写错误 facede）
    (r"\-provider/.*Facade(?:Impl)?\.java$", "facade_impl", "direct"),
    (r"\-api/.*Facade\.java$", "facade_api", "direct"),

    # Param/DTO 层（按域名匹配）
    (r"service/api/model/params/.*\.java$", "param", "name_match"),
    (r"service/api/model/dto/.*\.java$", "dto", "name_match"),
    # driverscore 风格的 Param/DTO
    (r"\-api/.*/params/.*\.java$", "param", "name_match"),
    (r"\-api/.*/dto/.*\.java$", "dto", "name_match"),
    (r"\-api/.*/model/.*\.java$", "dto", "name_match"),

    # Service 层（反向索引追踪）
    (r"provider/service/.*\.java$", "service", "reverse_lookup"),
    # driverscore 风格 provider 模块中的服务类
    (r"\-provider/.*/service/.*\.java$", "service", "reverse_lookup"),

    # Manager 层（反向索引追踪）
    (r"provider/manager/.*\.java$", "manager", "reverse_lookup"),

    # DAL 层（反向索引追踪）
    (r"dal/service/.*impl/.*\.java$", "dal_service_impl", "reverse_lookup"),
    (r"dal/service/.*\.java$", "dal_service", "reverse_lookup"),
    (r"dal/entity/.*\.java$", "dal_entity", "reverse_lookup"),
    (r"dal/mapper/.*\.java$", "dal_mapper", "reverse_lookup"),
    (r"dal/model/.*\.java$", "dal_model", "reverse_lookup"),

    # 公共层/配置（需人工评估）
    (r"common/utils/.*\.java$", "common_util", "manual"),
    (r"common/enums/.*\.java$", "common_enum", "reverse_lookup"),
    (r"common/constans/.*\.java$", "common_const", "reverse_lookup"),
    (r"common/model/.*\.java$", "common_model", "reverse_lookup"),
    (r"provider/config/.*\.java$", "config", "manual"),
    (r"provider/common/.*\.java$", "provider_common", "reverse_lookup"),

    # Convert 层
    (r"provider/convert/.*\.java$", "convert", "reverse_lookup"),

    # Client 防腐层
    (r"client/api/.*\.java$", "client", "reverse_lookup"),

    # Coordinator 协调层
    (r"coordinator/.*\.java$", "coordinator", "reverse_lookup"),

    # Listener 监听器（provider 内的 MQ 监听）
    (r"provider/listener/.*\.java$", "listener", "manual"),

    # Task 定时任务模块（不直接影响 Facade 接口）
    (r"task/handler/.*\.java$", "task_handler", "manual"),
    (r"task/service/.*\.java$", "task_service", "manual"),
    (r"task/model/.*\.java$", "task_model", "manual"),
    (r"task/client/.*\.java$", "task_client", "manual"),

    # Consumer 消费者模块（不直接影响 Facade 接口）
    (r"consumer/listener/.*\.java$", "consumer_listener", "manual"),
    (r"consumer/service/.*\.java$", "consumer_service", "manual"),
    (r"consumer/client/.*\.java$", "consumer_client", "manual"),
    (r"consumer/model/.*\.java$", "consumer_model", "manual"),
]


def classify_file(file_path):
    """
    对变更文件进行分层分类。

    参数:
        file_path: 相对于项目根目录的文件路径

    返回:
        (layer, strategy) 元组
        layer: 层级名称
        strategy: 处理策略 (direct/reverse_lookup/name_match/manual)
    """
    # 统一路径分隔符
    normalized = file_path.replace("\\", "/")

    for regex, layer, strategy in LAYER_RULES:
        if re.search(regex, normalized):
            return layer, strategy

    # 未匹配到任何规则
    return "unknown", "manual"
