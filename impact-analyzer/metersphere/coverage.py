"""
MeterSphere 场景用例覆盖分析模块

功能：将代码变更影响分析识别出的 Facade 端点，与 MS 中的 API 定义进行匹配，
     再通过 API 定义的"场景引用"查询，判断每个变更端点是否已有场景用例覆盖。

设计原则：
- 仅调用 MS 只读查询接口
- 不修改/执行任何用例
- 覆盖结果只写入 JSON/MD 产出物，不进入钉钉通知
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.error import HTTPError

from metersphere.client import MeterSphereClient, MeterSphereAuthError


def analyze_coverage(report, ms_config, include_uncovered_only=False, max_workers=8):
    """
    分析受影响端点在 MeterSphere 中的场景用例覆盖情况。

    参数:
        report: 影响分析报告 dict（会被追加 coverage 字段）
        ms_config: MS 配置 dict（baseUrl/accessKey/secretKey/projectId）
        include_uncovered_only: 是否只在报告中保留未覆盖端点（默认保留全部）
        max_workers: 场景引用查询并发线程数（默认 8）

    返回:
        coverage dict
    """
    ms_settings = ms_config.get("meterSphere", {})
    base_url = os.environ.get("MS_BASE_URL", ms_settings.get("baseUrl", ""))
    access_key = os.environ.get("MS_ACCESS_KEY", ms_settings.get("accessKey", ""))
    secret_key = os.environ.get("MS_SECRET_KEY", ms_settings.get("secretKey", ""))
    project_id = os.environ.get("MS_PROJECT_ID", ms_settings.get("projectId", ""))

    coverage = {
        "enabled": False,
        "base_url": base_url,
        "project_id": project_id,
        "total_endpoints": 0,
        "covered_endpoints": 0,
        "uncovered_endpoints": 0,
        "coverage_rate": "0%",
        "details": [],
        "note": "",
    }

    if not all([base_url, access_key, secret_key, project_id]):
        coverage["note"] = "MS 配置不完整（缺少 baseUrl/accessKey/secretKey/projectId），跳过覆盖分析。"
        report["coverage"] = coverage
        return coverage

    try:
        client = MeterSphereClient(base_url, access_key, secret_key)
    except MeterSphereAuthError as e:
        coverage["note"] = str(e)
        report["coverage"] = coverage
        return coverage

    # 拉取项目下全部 API 定义
    print("  [MS] 拉取 API 定义列表...")
    try:
        definitions = client.get_all_definitions(project_id)
    except Exception as e:
        coverage["note"] = "拉取 API 定义失败: {}".format(e)
        report["coverage"] = coverage
        return coverage

    if not definitions:
        coverage["note"] = "未从 MS 项目中找到 API 定义。"
        report["coverage"] = coverage
        return coverage

    print("  [MS] 共获取 {} 个 API 定义，开始匹配...".format(len(definitions)))

    # 构建 API 定义索引：key = (facade_simple_name, method_name) -> [definition, ...]
    def_index, path_index = _build_definition_index(definitions)

    # ---------------------------------------------------------------
    # 第一遍：匹配所有端点，记录每个端点对应的定义；收集需要查引用的唯一定义
    # ---------------------------------------------------------------
    endpoint_matches = []   # [(facade_name, endpoint, definition_or_None)]
    unique_def_ids = []     # 保持顺序的唯一定义 ID
    seen_def_ids = set()

    for interface in report.get("affected_interfaces", []):
        facade_name = interface.get("facade", "")
        if facade_name in ("GLOBAL", "UNKNOWN"):
            continue
        for endpoint in interface.get("endpoints", []):
            matched_defs = _find_matching_definitions(
                endpoint, facade_name, def_index, path_index, interface.get("api_path", ""))
            definition = matched_defs[0] if matched_defs else None
            endpoint_matches.append((facade_name, endpoint, definition))
            if definition:
                def_id = definition.get("id")
                if def_id and def_id not in seen_def_ids:
                    seen_def_ids.add(def_id)
                    unique_def_ids.append(def_id)

    # ---------------------------------------------------------------
    # 第二遍：并发查询场景引用
    # ---------------------------------------------------------------
    reference_cache = {}
    total_defs_to_query = len(unique_def_ids)
    print("  [MS] 查询场景引用: 共 {} 个定义（{} 并发）...".format(total_defs_to_query, max_workers))

    if total_defs_to_query:
        progress_lock = threading.Lock()
        done_count = [0]

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(_query_references, client, def_id, project_id): def_id
                for def_id in unique_def_ids
            }
            for fut in as_completed(future_map):
                def_id = future_map[fut]
                try:
                    reference_cache[def_id] = fut.result()
                except Exception as e:
                    reference_cache[def_id] = {"Copy": [], "REF": []}
                    print("  [MS] 查询定义 {} 的场景引用失败: {}".format(def_id, e))
                with progress_lock:
                    done_count[0] += 1
                    idx = done_count[0]
                if idx % 20 == 0 or idx == total_defs_to_query:
                    print("  [MS] 查询场景引用进度 {}/{}".format(idx, total_defs_to_query))

    # ---------------------------------------------------------------
    # 第三遍：组装明细
    # ---------------------------------------------------------------
    details = []
    covered_count = 0
    uncovered_count = 0
    external_only_count = 0
    total_count = 0

    for facade_name, endpoint, definition in endpoint_matches:
        total_count += 1

        if not definition:
            uncovered_count += 1
            details.append({
                "facade": facade_name,
                "endpoint": endpoint,
                "matched": False,
                "covered": False,
                "external_only": False,
                "scenarios": [],
                "scenarios_by_project": [],
                "note": "未在 MS 中找到对应 API 定义",
            })
            continue

        # 取匹配到的定义，从引用缓存中读取 Copy + REF 引用
        def_id = definition.get("id")
        raw_refs = []
        if def_id and def_id in reference_cache:
            for ref_type, refs in reference_cache[def_id].items():
                for ref in refs:
                    raw_refs.append((ref_type, ref))
        scenarios = _merge_scenario_refs(raw_refs)

        # 口径 B：仅当前项目的场景引用计为已覆盖；
        # 仅外部项目引用时标记 external_only（外部覆盖）
        current_scenarios = [
            s for s in scenarios
            if s.get("project_id") and s.get("project_id") == project_id
        ]
        external_only = len(scenarios) > 0 and len(current_scenarios) == 0
        is_covered = len(current_scenarios) > 0

        if is_covered:
            covered_count += 1
        elif external_only:
            external_only_count += 1
        else:
            uncovered_count += 1

        detail = {
            "facade": facade_name,
            "endpoint": endpoint,
            "matched": True,
            "definition_id": def_id,
            "definition_name": definition.get("name", ""),
            "definition_path": definition.get("path", ""),
            "covered": is_covered,
            "external_only": external_only,
            "scenarios": scenarios,
            "scenarios_by_project": _group_scenarios_by_project(scenarios, project_id),
        }
        if not include_uncovered_only or not is_covered:
            details.append(detail)

    rate = "0%"
    if total_count > 0:
        rate = "{:.1f}%".format(covered_count * 100.0 / total_count)

    coverage.update({
        "enabled": True,
        "total_endpoints": total_count,
        "covered_endpoints": covered_count,
        "uncovered_endpoints": uncovered_count,
        "external_only_endpoints": external_only_count,
        "coverage_rate": rate,
        "details": details,
        "note": "覆盖分析完成（口径：仅当前项目场景引用计为已覆盖）。",
    })

    report["coverage"] = coverage
    print("  [MS] 覆盖分析完成: 共 {} 个端点，已覆盖 {} 个，外部覆盖 {} 个，未覆盖 {} 个，覆盖率 {}".format(
        total_count, covered_count, external_only_count, uncovered_count, rate))
    return coverage


def _build_definition_index(definitions):
    """
    构建 API 定义索引。跳过已废弃（status=Trash）的定义，避免匹配到已删除的重复项。

    返回 (index, path_index):
        index: key = (facade_simple_name_lower, method_name_lower) -> [definition, ...]
            MS path 形如 /com.xxx.facade.DriverFacade/getDriverInfo，
            提取最后两段作为 facade 简单名和方法名。
        path_index: key = 规范化完整路径（小写、去首尾斜杠） -> [definition, ...]
            用于按 @Path 风格路径登记的 MS 项目的精确匹配
            （如 /api/v1/baseDriver/verifyLoginPassword）。
    """
    index = {}
    path_index = {}
    for d in definitions:
        if (d.get("status") or "").lower() == "trash":
            continue
        path = d.get("path", "") or ""
        norm = path.strip("/").lower()
        if norm:
            path_index.setdefault(norm, []).append(d)
        parts = [p for p in norm.split("/") if p]
        if len(parts) >= 2:
            facade_simple = parts[-2].split(".")[-1]
            method_part = parts[-1]
            key = (facade_simple, method_part)
            index.setdefault(key, []).append(d)
    return index, path_index


def _find_matching_definitions(endpoint, facade_name, def_index, path_index=None, api_path=""):
    """
    根据变更端点和 Facade 名查找匹配的 MS API 定义。

    匹配顺序：完整路径精确匹配 → (facade 简单名, 方法名) 索引 → path 后缀兜底。
    """
    endpoint = endpoint or ""
    facade_name = facade_name or ""

    ep_parts = [p for p in endpoint.strip("/").split("/") if p]
    if not ep_parts:
        return []
    method_name = ep_parts[-1]

    # 0. 完整路径精确匹配（MS 按 @Path 风格路径登记时直接命中）
    if path_index:
        norm_ep = endpoint.strip("/").lower()
        if norm_ep in path_index:
            return path_index[norm_ep]

    # 可能的 facade 简单名；追加 api_path 末段，
    # 兼容 MS 路径段不带 Base 前缀/Facade 后缀的情况（如 PaoTuiDriver vs BasePaoTuiDriverFacade）
    candidates = [facade_name]
    if facade_name.endswith("Facade"):
        candidates.append(facade_name[:-6])
    api_seg = [p for p in (api_path or "").strip("/").split("/") if p]
    if api_seg:
        candidates.append(api_seg[-1])

    matched = []
    seen_ids = set()

    # 1. 直接索引查找
    for candidate in candidates:
        key = (candidate.lower(), method_name.lower())
        for d in def_index.get(key, []):
            if d.get("id") not in seen_ids:
                seen_ids.add(d.get("id"))
                matched.append(d)

    # 2. 兜底：扫描所有定义，按 path 后缀匹配
    if not matched:
        for defs in def_index.values():
            for d in defs:
                path = (d.get("path") or "").lower()
                for candidate in candidates:
                    suffix = "/{}/{}".format(candidate.lower(), method_name.lower())
                    if path.endswith(suffix):
                        if d.get("id") not in seen_ids:
                            seen_ids.add(d.get("id"))
                            matched.append(d)
                        break

    return matched


def _merge_scenario_refs(raw_refs):
    """
    合并 Copy/REF 两种引用里的场景，按场景 id 去重。

    raw_refs: [(ref_type, ref_dict), ...]
    返回扁平场景列表，每项含 id/num/name/ref_type/project_id/project_name。
    """
    merged = {}
    order = []
    for ref_type, ref in raw_refs:
        sid = ref.get("id") or ""
        if sid not in merged:
            merged[sid] = {
                "id": sid,
                "num": ref.get("num") or ref.get("customNum") or "",
                "name": ref.get("name", "未命名场景"),
                "ref_type": ref_type,
                "project_id": ref.get("projectId") or "",
                "project_name": ref.get("projectName") or "",
            }
            order.append(sid)
        elif ref_type not in merged[sid]["ref_type"]:
            merged[sid]["ref_type"] = "{}/{}".format(merged[sid]["ref_type"], ref_type)
    return [merged[sid] for sid in order]


def _group_scenarios_by_project(scenarios, current_project_id):
    """
    按所属项目对场景分组。

    排序：当前项目固定第一，其余项目按引用数降序，未知项目排最后。
    返回 [{"project", "project_id", "is_current", "count", "nums"}]
    """
    groups = {}
    order = []
    for s in scenarios:
        pid = s.get("project_id") or ""
        pname = s.get("project_name") or "未知项目"
        key = pid or pname
        if key not in groups:
            groups[key] = {
                "project": pname,
                "project_id": pid,
                "is_current": bool(pid) and pid == current_project_id,
                "count": 0,
                "nums": [],
            }
            order.append(key)
        g = groups[key]
        g["count"] += 1
        g["nums"].append(s.get("num") or s.get("id") or "")

    def _sort_key(g):
        if g["is_current"]:
            rank = 0
        elif g["project"] == "未知项目":
            rank = 2
        else:
            rank = 1
        return (rank, -g["count"], g["project"])

    result = [groups[k] for k in order]
    result.sort(key=_sort_key)
    return result


def _query_references(client, definition_id, project_id):
    """查询某个 API 定义的全部场景引用（Copy + REF）。"""
    result = {"Copy": [], "REF": []}
    for ref_type in ("Copy", "REF"):
        try:
            refs = client.get_all_definition_references(definition_id, project_id, ref_type=ref_type)
            result[ref_type] = refs or []
        except HTTPError:
            result[ref_type] = []
    return result
