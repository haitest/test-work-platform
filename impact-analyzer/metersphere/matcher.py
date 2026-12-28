"""
MeterSphere 用例匹配模块

功能：将受影响的 Facade 接口匹配到 MeterSphere 中的场景用例模块，
     查询关联用例数量和名称列表。

安全：仅调用只读查询接口，不修改/执行任何用例。
"""

import os

from metersphere.client import MeterSphereClient


def match_cases_for_report(report, ms_config):
    """
    为分析报告中的每个受影响接口匹配 MeterSphere 用例。

    参数:
        report: 分析报告 dict（会被原地修改，追加 ms_cases 字段）
        ms_config: MeterSphere 配置 dict

    环境变量优先级高于配置文件：
        MS_BASE_URL, MS_API_KEY, MS_PROJECT_ID
    """
    ms_settings = ms_config.get("meterSphere", {})
    base_url = os.environ.get("MS_BASE_URL", ms_settings.get("baseUrl", ""))
    api_key = os.environ.get("MS_API_KEY", ms_settings.get("apiKey", ""))
    project_id = os.environ.get("MS_PROJECT_ID", ms_settings.get("projectId", ""))

    if not all([base_url, api_key, project_id]):
        print("  [MS] 配置不完整（缺少 baseUrl/apiKey/projectId），跳过。")
        return

    module_mapping = ms_config.get("moduleMapping", {})
    default_match_mode = ms_config.get("defaultMatchMode", "fuzzy")

    client = MeterSphereClient(base_url, api_key)

    # 获取模块树（一次性）
    print("  [MS] 获取模块树...")
    modules = client.get_module_list(project_id)
    if not modules:
        print("  [MS] 无法获取模块列表，跳过用例匹配。")
        return

    # 为每个受影响接口匹配用例
    for interface in report.get("affected_interfaces", []):
        facade_name = interface["facade"]

        # 跳过非具体接口
        if facade_name in ("GLOBAL", "UNKNOWN"):
            interface["ms_cases"] = {"count": 0, "note": "非具体接口，无法匹配"}
            continue

        # 查找匹配的模块
        matched_module_ids = _find_matching_modules(
            facade_name, modules, module_mapping, default_match_mode
        )

        if not matched_module_ids:
            interface["ms_cases"] = {"count": 0, "note": "未找到对应模块"}
            continue

        # 查询该模块下的场景用例
        cases = client.get_scenario_list(project_id, module_ids=matched_module_ids)
        case_names = [c.get("name", "未命名") for c in cases] if cases else []

        interface["ms_cases"] = {
            "count": len(case_names),
            "cases": case_names[:20],  # 最多展示 20 个
            "module_ids": matched_module_ids,
        }

    print(f"  [MS] 用例匹配完成。")


def _find_matching_modules(facade_name, modules, module_mapping, default_match_mode):
    """
    根据 Facade 名查找匹配的 MeterSphere 模块 ID。

    匹配策略：
    1. 精确匹配：配置中指定了 modulePath，按路径匹配
    2. 模糊匹配：模块名包含 Facade 名（去掉 Facade 后缀也尝试）
    """
    matched_ids = []

    # 检查配置中是否有精确映射
    mapping_entry = module_mapping.get(facade_name, {})
    match_mode = mapping_entry.get("matchMode", default_match_mode)
    module_path = mapping_entry.get("modulePath", "")

    if module_path and match_mode == "exact":
        # 精确路径匹配
        for m in modules:
            m_path = m.get("path", "") or m.get("name", "")
            if module_path in m_path or m_path in module_path:
                matched_ids.append(m["id"])
        if matched_ids:
            return matched_ids

    # 模糊匹配：模块名包含 Facade 名
    # 尝试多种匹配关键词
    keywords = [
        facade_name,                          # DriverFacade
        facade_name.replace("Facade", ""),    # Driver
        facade_name.lower(),                  # driverfacade
    ]

    for m in modules:
        m_name = (m.get("name", "") or "").lower()
        for kw in keywords:
            if kw.lower() in m_name:
                if m["id"] not in matched_ids:
                    matched_ids.append(m["id"])
                break

    return matched_ids
