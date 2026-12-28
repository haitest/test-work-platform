"""
风险评估模块

功能：根据变更层级和 diff 内容评估风险等级。
"""

import re


# 层级 → 默认风险等级
LAYER_RISK_MAP = {
    "facade_impl": "high",
    "facade_api": "high",
    "service": "high",
    "dal_service": "high",
    "dal_service_impl": "high",
    "dal_entity": "high",
    "dal_mapper": "high",
    "dal_model": "high",
    "manager": "high",
    "param": "medium",
    "dto": "medium",
    "common_enum": "medium",
    "common_const": "medium",
    "common_model": "medium",
    "provider_common": "medium",
    "convert": "medium",
    "client": "medium",
    "coordinator": "medium",
    "common_util": "manual",
    "config": "manual",
    "listener": "manual",
    "task_handler": "manual",
    "task_service": "manual",
    "task_model": "manual",
    "task_client": "manual",
    "consumer_listener": "manual",
    "consumer_service": "manual",
    "consumer_client": "manual",
    "consumer_model": "manual",
    "unknown": "manual",
}

# diff 内容中的高风险特征
HIGH_RISK_PATTERNS = [
    r"setSql\(",           # MyBatis-Plus 增量 SQL
    r"\.eq\(",             # WHERE 条件变更
    r"\.in\(",             # WHERE IN 条件
    r"@TableName",         # 表名注解变更
    r"@TableField",        # 字段注解变更
    r"throw new",          # 新增异常抛出
    r"BizException",       # 业务异常
    r"@NotNull",           # 校验注解变更
    r"@NotBlank",          # 校验注解变更
    r"@Valid",             # 校验注解变更
]

# diff 内容中的低风险特征（覆盖默认判断）
LOW_RISK_PATTERNS = [
    r"^\s*//",             # 纯注释
    r"LogHelper\.",        # 仅日志变更
    r"log\.",              # 仅日志变更
    r"^\s*\*",             # Javadoc 注释
]


def assess_risk(layer, diff_content):
    """
    评估变更风险等级。

    参数:
        layer: 文件所属层级
        diff_content: git diff 内容

    返回: "high" / "medium" / "low" / "manual"
    """
    # 基础风险由层级决定
    base_risk = LAYER_RISK_MAP.get(layer, "manual")

    if not diff_content:
        return base_risk

    # 提取实际变更行
    changed_lines = _extract_changed_lines(diff_content)
    if not changed_lines:
        return "low"

    # 检查是否全部为低风险变更（日志、注释）
    all_low_risk = True
    has_high_risk = False

    for line in changed_lines:
        # 检查高风险特征
        for pattern in HIGH_RISK_PATTERNS:
            if re.search(pattern, line):
                has_high_risk = True
                break

        # 检查是否为低风险行
        is_low = False
        for pattern in LOW_RISK_PATTERNS:
            if re.search(pattern, line):
                is_low = True
                break
        if not is_low and line.strip():
            all_low_risk = False

    # 最终判定
    if has_high_risk:
        return "high"
    if all_low_risk:
        return "low"
    return base_risk


def _extract_changed_lines(diff_content):
    """从 diff 中提取实际变更的代码行（去除 +++/--- 头）"""
    lines = []
    for line in diff_content.split("\n"):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+") or line.startswith("-"):
            lines.append(line[1:])  # 去掉 +/- 前缀
    return lines
