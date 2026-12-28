"""
依赖追踪模块

功能：
1. 扫描所有 FacadeImpl 的 import 语句，构建反向依赖索引
2. 根据变更文件的层级和策略，追踪到受影响的 Facade 接口

安全：仅读取文件内容，不做任何修改。
"""

import re
import os
from pathlib import Path
from collections import defaultdict


def build_reverse_index(project_root):
    """
    扫描所有 Facade 实现文件，构建反向依赖索引。

    支持两种仓库结构：
    - uupt-middle-driver 风格：provider/facade/*FacadeImpl.java
    - uupt-driver-driverscore-service 风格：*-provider/**/*FacadeImpl.java

    返回:
        reverse_index: {被依赖的类名: {Facade名, ...}}
        facade_paths: {Facade名: API基础路径}
        facade_endpoints: {Facade名: [{"full_path": ..., "method_name": ...}, ...]}
        param_endpoint_map: {Param类名: 完整接口路径}
        facade_called_methods: {Facade名: {方法调用名, ...}}（FacadeImpl 方法体中调用的方法名集合）
    """
    reverse_index = defaultdict(set)
    facade_paths = {}
    facade_endpoints = defaultdict(list)
    param_endpoint_map = {}
    facade_called_methods = defaultdict(set)

    # 多模式匹配 Facade 实现文件
    facade_files = set()
    root = Path(project_root)

    # 模式1：*FacadeImpl.java（uupt-middle-driver 风格，provider/facade/ 目录）
    for f in root.glob("**/provider/facade/*FacadeImpl.java"):
        facade_files.add(f)

    # 模式2：*-provider 模块中的 *FacadeImpl.java（driverscore 风格，目录可能拼写为 facede）
    for f in root.glob("**/*-provider/**/*FacadeImpl.java"):
        facade_files.add(f)

    # 模式3：*-provider 模块中的 *Facade.java（无 Impl 后缀的实现类）
    for f in root.glob("**/*-provider/**/*Facade.java"):
        facade_files.add(f)

    # 模式4：兜底 - 任何 provider 目录下的 *FacadeImpl.java
    for f in root.glob("**/provider/**/*FacadeImpl.java"):
        facade_files.add(f)

    for file_path in facade_files:
        # 排除 API 模块中的接口定义（只扫描实现）
        path_str = str(file_path).replace("\\", "/")
        if "-api/" in path_str:
            continue

        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue

        # 提取 Facade 名称：FacadeImpl → 去 Impl；Facade → 保持
        facade_name = file_path.stem
        if facade_name.endswith("Impl"):
            facade_name = facade_name[:-4]

        # 提取类级 @Path 注解
        base_path = _extract_class_path(content)
        facade_paths[facade_name] = base_path

        # 提取方法级 @Path 和参数类型，构建完整接口路径
        methods = _extract_method_endpoints(content, base_path)
        for m in methods:
            facade_endpoints[facade_name].append({
                "full_path": m["full_path"],
                "method_name": m["method_name"],
            })
            # 关联 Param 类名 → 完整路径
            for param_class in m["param_types"]:
                param_endpoint_map[param_class] = m["full_path"]

        # 提取所有项目内部 import（兼容 com.uupt.middle.* 和 com.uupt.driver.*）
        imports = re.findall(r"import\s+(com\.uupt\.\w+[\w.]*);", content)
        for imp in imports:
            class_name = imp.split(".")[-1]

            # 排除自身 Facade 接口
            if class_name == facade_name:
                continue
            # 排除 Java 标准库误匹配
            if class_name in ("Result", "PageResult", "Serializable"):
                continue

            reverse_index[class_name].add(facade_name)

        # 提取方法体中调用的方法名（形如 xxx.methodName( ），用于方法级二次确认
        facade_called_methods[facade_name] = set(re.findall(r"\.([A-Za-z_]\w*)\s*\(", content))

    return dict(reverse_index), facade_paths, dict(facade_endpoints), param_endpoint_map, dict(facade_called_methods)


def trace_to_facades(file_path, layer, strategy, reverse_index, facade_paths,
                     project_root, facade_endpoints=None, param_endpoint_map=None,
                     changed_methods=None, facade_called_methods=None):
    """
    根据变更文件追踪到受影响的 Facade。

    参数:
        changed_methods: set(str) | None
            仅当策略为 direct 时生效。非 None 且非空时，按方法名过滤 Facade endpoint；
            为 None 或空时保留该 Facade 全部 endpoint（用于删除/无法精确解析的场景）。
        facade_called_methods: {Facade名: {调用方法名, ...}} | None
            用于反向追踪的方法级二次确认：Facade 引用了变更类但未直接调用变更方法时，
            降级为间接影响（indirect_only）。

    返回: [{"facade": name, "api_path": path, "endpoints": [...], "reason": str}, ...]
    """
    if facade_endpoints is None:
        facade_endpoints = {}
    if param_endpoint_map is None:
        param_endpoint_map = {}

    class_name = Path(file_path).stem
    normalized_path = file_path.replace("\\", "/")

    if strategy == "direct":
        return _trace_direct(class_name, facade_paths, facade_endpoints, changed_methods)

    elif strategy == "reverse_lookup":
        return _trace_reverse(class_name, layer, reverse_index, facade_paths,
                              facade_endpoints, param_endpoint_map, changed_methods,
                              facade_called_methods)

    elif strategy == "name_match":
        return _trace_name_match(class_name, normalized_path, reverse_index, facade_paths,
                                 facade_endpoints, param_endpoint_map, changed_methods,
                                 facade_called_methods)

    elif strategy == "manual":
        return [{
            "facade": "GLOBAL",
            "api_path": "",
            "endpoints": [],
            "reason": f"公共/配置类变更，影响面不确定: {class_name}",
        }]

    return []


def _trace_direct(class_name, facade_paths, facade_endpoints, changed_methods=None):
    """Facade 层直接变更，支持按方法名精确过滤 endpoint。"""
    facade_name = class_name.replace("Impl", "")
    api_path = facade_paths.get(facade_name, "")
    endpoints = facade_endpoints.get(facade_name, [])

    # 如果识别到具体变更方法，则只保留对应 endpoint；否则保留全部（删除文件/无法解析时）
    if changed_methods:
        filtered = [ep for ep in endpoints if ep.get("method_name") in changed_methods]
        if filtered:
            endpoints = filtered

    return [{
        "facade": facade_name,
        "api_path": api_path,
        "endpoints": [ep["full_path"] for ep in endpoints],
        "reason": f"接口层直接变更: {class_name}",
    }]


def _trace_reverse(class_name, layer, reverse_index, facade_paths,
                   facade_endpoints=None, param_endpoint_map=None, changed_methods=None,
                   facade_called_methods=None):
    """通过反向索引追踪"""
    if facade_endpoints is None:
        facade_endpoints = {}
    if param_endpoint_map is None:
        param_endpoint_map = {}

    affected_facades = reverse_index.get(class_name, set())

    # 如果没找到，尝试去掉 Impl 后缀再查（如 DriverAccountServiceImpl → DriverAccountService）
    if not affected_facades and class_name.endswith("Impl"):
        affected_facades = reverse_index.get(class_name[:-4], set())

    if affected_facades:
        results = []
        # 检查是否有精确的 Param → endpoint 映射
        precise_endpoint = param_endpoint_map.get(class_name, "")

        for facade in affected_facades:
            api_path = facade_paths.get(facade, "")
            endpoints = facade_endpoints.get(facade, [])

            # 方法级二次确认：Facade 引用了变更类，但方法体未直接调用任何变更方法
            # → 降级为间接影响（不展开该 Facade 的全部 endpoint）
            if changed_methods and facade_called_methods is not None:
                called = facade_called_methods.get(facade)
                if called is not None and not (called & set(changed_methods)):
                    results.append({
                        "facade": facade,
                        "api_path": api_path,
                        "endpoints": [],
                        "indirect_only": True,
                        "reason": "{} 层变更，{} 引用 {} 但未直接调用变更方法 {}（降级为间接影响）".format(
                            layer, facade, class_name, "、".join(sorted(changed_methods))),
                    })
                    continue

            # 如果有精确匹配，只展示对应 endpoint
            if precise_endpoint:
                endpoints = [ep for ep in endpoints if ep["full_path"] == precise_endpoint]
                if endpoints:
                    api_path = precise_endpoint
                else:
                    endpoints = facade_endpoints.get(facade, [])

            # 对于 Param/DTO 等 name_match 走 reverse 兜底时，也尝试按方法名过滤
            if changed_methods:
                filtered = [ep for ep in endpoints if ep.get("method_name") in changed_methods]
                if filtered:
                    endpoints = filtered

            results.append({
                "facade": facade,
                "api_path": api_path,
                "endpoints": [ep["full_path"] for ep in endpoints],
                "reason": f"{layer} 层变更，被 {facade} 引用: {class_name}",
            })
        return results
    else:
        # 索引中未找到调用方
        return [{
            "facade": "UNKNOWN",
            "api_path": "",
            "endpoints": [],
            "reason": f"未找到调用方 Facade（可能是新类或索引未覆盖）: {class_name}",
        }]


def _trace_name_match(class_name, file_path, reverse_index, facade_paths,
                      facade_endpoints=None, param_endpoint_map=None, changed_methods=None,
                      facade_called_methods=None):
    """
    Param/DTO 按业务域名匹配 Facade。
    优先使用 param_endpoint_map 精确匹配，其次域名匹配，最后反向索引兜底。
    """
    if facade_endpoints is None:
        facade_endpoints = {}
    if param_endpoint_map is None:
        param_endpoint_map = {}

    # 优先：精确的 Param → endpoint 映射
    precise_endpoint = param_endpoint_map.get(class_name, "")
    if precise_endpoint:
        # 从 endpoint 反查所属 Facade
        for facade, eps in facade_endpoints.items():
            ep_paths = [ep["full_path"] for ep in eps]
            if precise_endpoint in ep_paths:
                return [{
                    "facade": facade,
                    "api_path": precise_endpoint,
                    "endpoints": [precise_endpoint],
                    "reason": f"Param 精确匹配: {class_name} → {precise_endpoint}",
                }]

    # 从路径中提取业务域（params/ 或 dto/ 后面的子目录名）
    domain_match = re.search(r"(?:params|dto)/(\w+)/", file_path)
    if not domain_match:
        # 无法提取域名，走反向索引兜底
        return _trace_reverse(class_name, "param/dto", reverse_index, facade_paths,
                              facade_endpoints, param_endpoint_map, changed_methods,
                              facade_called_methods)

    domain = domain_match.group(1).lower()

    # 域名 → Facade 映射规则
    domain_facade_map = {
        "driver": ["DriverFacade", "DriverInfoFacade", "DriverConfigFacade"],
        "paotuidriver": ["PaoTuiDriverFacade"],
        "jiazhengdriver": ["JiaZhengDriverFacade"],
        "daijiadriver": ["DaiJiaDriverFacade"],
        "driverbase": ["BaseDriverFacade", "BaseDriverWriteFacade"],
        "paotui": ["BasePaoTuiDriverFacade", "BasePaoTuiDriverWriteFacade"],
        "jiazheng": ["BaseJiaZhengDriverFacade", "BaseJiaZhengDriverWriteFacade"],
        "freight": ["BaseFreightDriverFacade", "StatsFreightDriverFacade"],
        "stats": ["StatsDriverFacade", "StatsDriverStatisticsFacade"],
    }

    matched_facades = domain_facade_map.get(domain, [])

    if matched_facades:
        # 只保留实际存在的 Facade
        existing = [f for f in matched_facades if f in facade_paths]
        if existing:
            results = []
            for f in existing:
                endpoints = facade_endpoints.get(f, [])
                if changed_methods:
                    filtered = [ep for ep in endpoints if ep.get("method_name") in changed_methods]
                    if filtered:
                        endpoints = filtered
                results.append({
                    "facade": f,
                    "api_path": facade_paths.get(f, ""),
                    "endpoints": [ep["full_path"] for ep in endpoints],
                    "reason": f"Param/DTO 域名匹配 ({domain}): {class_name}",
                })
            return results

    # 兜底：反向索引
    return _trace_reverse(class_name, "param/dto", reverse_index, facade_paths,
                          facade_endpoints, param_endpoint_map, changed_methods,
                          facade_called_methods)


def _extract_class_path(content):
    """提取类级 @Path 注解的值"""
    # 匹配 @Path("/api/v1/xxx") 在 public class 之前
    match = re.search(r'@Path\("([^"]+)"\)\s*(?:\n\s*@\w+(?:\([^)]*\))?\s*)*\n\s*public\s+class', content)
    if match:
        return match.group(1)
    return ""


def _extract_method_endpoints(content, base_path):
    """
    提取方法级 @Path 注解，组合为完整接口路径。

    返回: [{"full_path": "/api/xxx/yyy", "method_name": "methodName", "param_types": ["XxxParam"]}, ...]
    """
    endpoints = []

    # 匹配方法级 @Path + 方法签名（支持注解和方法之间有其他注解行）
    # 模式：@Path("/xxx") ... public ReturnType methodName(ParamType paramName)
    method_pattern = re.compile(
        r'@Path\("([^"]+)"\)'           # 方法级 @Path
        r'[^{]*?'                        # 中间可能有 @POST @Override 等注解
        r'public\s+\S+(?:<[^>]*>)?\s+'  # 返回类型（含泛型）
        r'(\w+)\s*'                      # 方法名
        r'\(([^)]*)\)',                  # 参数列表
        re.DOTALL
    )

    for match in method_pattern.finditer(content):
        method_path = match.group(1)
        method_name = match.group(2)
        params_str = match.group(3)

        # 组合完整路径
        full_path = base_path.rstrip("/") + "/" + method_path.lstrip("/")

        # 提取参数类型名（排除基本类型和常见框架类型）
        param_types = []
        if params_str.strip():
            for param in params_str.split(","):
                param = param.strip()
                # 去掉注解（如 @Validated）
                param = re.sub(r'@\w+\s*', '', param).strip()
                parts = param.split()
                if len(parts) >= 2:
                    type_name = parts[-2]  # 类型在变量名前
                    # 去掉泛型
                    type_name = re.sub(r'<.*>', '', type_name)
                    # 排除基本类型和框架类型
                    if type_name not in ("String", "Long", "Integer", "int", "long",
                                         "Boolean", "boolean", "List", "Map"):
                        param_types.append(type_name)

        endpoints.append({
            "full_path": full_path,
            "method_name": method_name,
            "param_types": param_types,
        })

    # 对于没有方法级 @Path 的 public 方法，用 base_path + 方法名作为路径
    all_methods_pattern = re.compile(
        r'public\s+\S+(?:<[^>]*>)?\s+(\w+)\s*\(([^)]*)\)',
    )
    methods_with_path = {e["method_name"] for e in endpoints}

    for match in all_methods_pattern.finditer(content):
        method_name = match.group(1)
        # 跳过构造方法和已有 @Path 的方法
        if method_name in methods_with_path:
            continue
        if method_name[0].isupper():  # 构造方法
            continue

        params_str = match.group(2)
        full_path = base_path.rstrip("/") + "/" + method_name

        param_types = []
        if params_str.strip():
            for param in params_str.split(","):
                param = param.strip()
                param = re.sub(r'@\w+\s*', '', param).strip()
                parts = param.split()
                if len(parts) >= 2:
                    type_name = parts[-2]
                    type_name = re.sub(r'<.*>', '', type_name)
                    if type_name not in ("String", "Long", "Integer", "int", "long",
                                         "Boolean", "boolean", "List", "Map"):
                        param_types.append(type_name)

        endpoints.append({
            "full_path": full_path,
            "method_name": method_name,
            "param_types": param_types,
        })

    return endpoints
