"""
Diff 变更摘要模块

功能：从 git diff 内容中提取人类可读的变更描述，
     明确告知"改了什么"（方法、字段、注解、逻辑）。
"""

import re


def summarize_change(diff_content, file_path, layer):
    """
    从 diff 内容中提取变更摘要。

    返回: 一句话描述改了什么（中文）
    """
    if not diff_content:
        return "无实质变更"

    changed_lines = _extract_changed_lines(diff_content)
    if not changed_lines:
        return "格式调整"

    summaries = []

    # 1. 检测修改了哪些方法
    methods = _detect_method_changes(diff_content)
    if methods:
        if len(methods) <= 3:
            summaries.append("修改了 {} 方法".format("、".join(methods)))
        else:
            summaries.append("修改了 {} 等 {} 个方法".format("、".join(methods[:2]), len(methods)))

    # 2. 检测字段变更（Param/DTO/Entity）
    field_changes = _detect_field_changes(changed_lines)
    if field_changes:
        summaries.append(field_changes)

    # 3. 检测注解变更
    annotation_changes = _detect_annotation_changes(changed_lines)
    if annotation_changes:
        summaries.append(annotation_changes)

    # 4. 检测 SQL/数据访问变更
    sql_changes = _detect_sql_changes(changed_lines)
    if sql_changes:
        summaries.append(sql_changes)

    # 5. 检测异常/校验变更
    validation_changes = _detect_validation_changes(changed_lines)
    if validation_changes:
        summaries.append(validation_changes)

    # 6. 检测外部调用变更
    rpc_changes = _detect_rpc_changes(changed_lines)
    if rpc_changes:
        summaries.append(rpc_changes)

    if not summaries:
        # 兜底：描述变更规模
        add_count = sum(1 for l in changed_lines if l.startswith("+"))
        del_count = sum(1 for l in changed_lines if l.startswith("-"))
        summaries.append("代码调整（+{} -{} 行）".format(add_count, del_count))

    return "；".join(summaries[:3])


def _extract_changed_lines(diff_content):
    """提取变更行（带 +/- 前缀）"""
    lines = []
    for line in diff_content.split("\n"):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+") or line.startswith("-"):
            lines.append(line)
    return lines


def _detect_method_changes(diff_content):
    """从 diff 的 @@ hunk header 和变更行中检测被修改的方法名"""
    methods = set()

    # 方式1：从 @@ hunk header 提取（Java diff 通常包含方法签名）
    # 格式：@@ -10,5 +10,7 @@ public Result<Void> initWeightItemConfig(...)
    hunk_pattern = re.compile(
        r'@@[^@]*@@\s*(?:public|private|protected)?\s*\S*\s+(\w+)\s*\('
    )
    for match in hunk_pattern.finditer(diff_content):
        method_name = match.group(1)
        if method_name not in ("if", "for", "while", "switch", "catch", "new"):
            methods.add(method_name)

    # 方式2：从变更行中查找方法签名
    method_sig_pattern = re.compile(
        r'(?:public|private|protected)\s+\S+(?:<[^>]*>)?\s+(\w+)\s*\('
    )
    for line in diff_content.split("\n"):
        if line.startswith("+") or line.startswith("-"):
            content = line[1:]
            for match in method_sig_pattern.finditer(content):
                name = match.group(1)
                if name not in ("if", "for", "while", "switch", "catch", "new", "return"):
                    methods.add(name)

    return list(methods)


def _detect_field_changes(changed_lines):
    """检测字段新增/删除/修改（含值变更）"""
    added_fields = {}   # {field_name: line_content}
    removed_fields = {}  # {field_name: line_content}

    # Java 字段声明：private/protected Type fieldName = value;
    field_decl_pattern = re.compile(
        r'(?:private|protected)\s+(\S+)\s+(\w+)\s*(?:=\s*([^;]+))?\s*;'
    )
    # setter 调用：xxx.setFieldName(value) 或 xxx.fieldName = value
    setter_pattern = re.compile(
        r'\.set([A-Z]\w*)\(([^)]*)\)'
    )
    # 赋值语句：fieldName = value
    assign_pattern = re.compile(
        r'(\w+)\s*=\s*([^;]+);'
    )

    for line in changed_lines:
        content = line[1:].strip()

        # 尝试字段声明匹配
        match = field_decl_pattern.search(content)
        if match:
            field_type = match.group(1)
            field_name = match.group(2)
            field_value = match.group(3) or ""
            if field_type not in ("static", "final", "return", "throw"):
                if line.startswith("+"):
                    added_fields[field_name] = field_value.strip()
                elif line.startswith("-"):
                    removed_fields[field_name] = field_value.strip()
                continue

        # 尝试 setter 匹配
        match = setter_pattern.search(content)
        if match:
            # setTargetCityId → targetCityId
            field_name = match.group(1)[0].lower() + match.group(1)[1:]
            field_value = match.group(2).strip()
            if line.startswith("+"):
                added_fields[field_name] = field_value
            elif line.startswith("-"):
                removed_fields[field_name] = field_value
            continue

    # 分类：同时出现在 added 和 removed 中 = 修改值
    modified_fields = []
    pure_added = []
    pure_removed = []

    for name in added_fields:
        if name in removed_fields:
            old_val = removed_fields[name]
            new_val = added_fields[name]
            if old_val and new_val and old_val != new_val:
                modified_fields.append("{}（{} → {}）".format(name, old_val, new_val))
            else:
                modified_fields.append(name)
        else:
            pure_added.append(name)

    for name in removed_fields:
        if name not in added_fields:
            pure_removed.append(name)

    parts = []
    if modified_fields:
        parts.append("修改了 {}".format("、".join(modified_fields[:3])))
    if pure_added:
        parts.append("新增字段 {}".format("、".join(pure_added[:3])))
    if pure_removed:
        parts.append("移除字段 {}".format("、".join(pure_removed[:3])))

    return "，".join(parts) if parts else ""


def _detect_annotation_changes(changed_lines):
    """检测注解变更"""
    annotations = set()
    annotation_pattern = re.compile(r'@(\w+)')

    for line in changed_lines:
        content = line[1:].strip()
        for match in annotation_pattern.finditer(content):
            ann = match.group(1)
            if ann in ("NotNull", "NotBlank", "NotEmpty", "Valid", "Validated",
                       "TableName", "TableField", "Deprecated", "POST", "GET", "Path"):
                annotations.add(ann)

    if annotations:
        return "变更注解 @{}".format("、@".join(list(annotations)[:3]))
    return ""


def _detect_sql_changes(changed_lines):
    """检测 SQL/数据访问变更"""
    sql_keywords = []

    for line in changed_lines:
        content = line[1:]
        if re.search(r'setSql\(|\.eq\(|\.in\(|\.update\(|\.insert\(|wrapper\.', content):
            if "setSql" in content:
                sql_keywords.append("增量SQL")
            elif ".eq(" in content or ".in(" in content:
                sql_keywords.append("查询条件")
            elif ".update(" in content or ".insert(" in content:
                sql_keywords.append("写操作")

    if sql_keywords:
        unique = list(dict.fromkeys(sql_keywords))
        return "变更了{}".format("、".join(unique))
    return ""


def _detect_validation_changes(changed_lines):
    """检测校验/异常逻辑变更"""
    changes = []

    for line in changed_lines:
        content = line[1:]
        if "throw new" in content or "BizException" in content:
            changes.append("异常抛出逻辑")
        elif "Result.fail" in content:
            changes.append("失败返回逻辑")
        elif re.search(r'if\s*\(', content) and ("null" in content or "<=" in content or ">=" in content):
            changes.append("参数校验逻辑")

    if changes:
        unique = list(dict.fromkeys(changes))[:2]
        return "修改了{}".format("、".join(unique))
    return ""


def _detect_rpc_changes(changed_lines):
    """检测外部服务调用变更"""
    calls = set()
    # 匹配 xxxClient.xxx() 或 xxxFacade.xxx() 或 xxxService.xxx()
    rpc_pattern = re.compile(r'(\w+(?:Client|Facade|Helper))\s*\.\s*(\w+)\s*\(')

    for line in changed_lines:
        content = line[1:]
        for match in rpc_pattern.finditer(content):
            calls.add("{}.{}".format(match.group(1), match.group(2)))

    if calls:
        unique = list(calls)[:3]
        return "变更了外部调用 {}".format("、".join(unique))
    return ""


def extract_change_points(diff_content, file_path, layer, changed_methods=None):
    """
    从 diff 内容中提取结构化改动点标签（用于按接口展示改动类型）。

    参数:
        diff_content: git diff 文本
        file_path: 变更文件路径
        layer: 文件层级（来自 classifier）
        changed_methods: 变更涉及的方法名列表（可选）

    返回:
        list[str]  改动点标签列表，如 ["请求参数新增：cityId", "内部逻辑变更（calcPrice）"]
    """
    if not diff_content:
        return []

    changed_lines = _extract_changed_lines(diff_content)
    if not changed_lines:
        return []

    points = []

    # ---- Param 层：请求参数变更 ----
    if layer == "param":
        added, removed, modified = _categorize_field_changes(changed_lines)
        if added:
            points.append("请求参数新增：{}".format("、".join(added[:5])))
        if removed:
            points.append("请求参数移除：{}".format("、".join(removed[:5])))
        if modified:
            points.append("请求参数修改：{}".format("、".join(modified[:5])))
        # 校验注解变更
        ann = _detect_annotation_changes(changed_lines)
        if ann:
            points.append(ann)

    # ---- DTO 层：响应字段变更 ----
    elif layer == "dto":
        added, removed, modified = _categorize_field_changes(changed_lines)
        if added:
            points.append("响应字段新增：{}".format("、".join(added[:5])))
        if removed:
            points.append("响应字段移除：{}".format("、".join(removed[:5])))
        if modified:
            points.append("响应字段修改：{}".format("、".join(modified[:5])))
        ann = _detect_annotation_changes(changed_lines)
        if ann:
            points.append(ann)

    # ---- Facade 层：区分接口签名变更 vs 内部逻辑变更 ----
    elif layer in ("facade_impl", "facade_api"):
        sig_methods = _detect_signature_changes(diff_content, changed_methods)
        if sig_methods:
            points.append("接口签名变更（{}）".format("、".join(sig_methods[:3])))
        body_methods = _detect_method_changes(diff_content)
        logic_methods = [m for m in body_methods if m not in sig_methods]
        if logic_methods:
            points.append("内部逻辑变更（{}）".format("、".join(logic_methods[:3])))
        elif not sig_methods and body_methods:
            # 所有变更方法都识别为签名变更的候选，但若无签名行匹配则归为逻辑
            points.append("内部逻辑变更（{}）".format("、".join(body_methods[:3])))

    # ---- Service/Manager/Client/Coordinator/Convert/Provider_common 层：内部逻辑变更 ----
    elif layer in ("service", "manager", "client", "coordinator", "convert", "provider_common"):
        methods = changed_methods or _detect_method_changes(diff_content)
        if methods:
            points.append("内部逻辑变更（{}）".format("、".join(list(methods)[:3] if not isinstance(methods, list) else methods[:3])))
        else:
            points.append("内部逻辑变更")

    # ---- DAL 层：数据访问变更 ----
    elif layer.startswith("dal_"):
        sql = _detect_sql_changes(changed_lines)
        if sql:
            points.append(sql)
        if layer == "dal_entity":
            added, removed, modified = _categorize_field_changes(changed_lines)
            if added or removed or modified:
                fields = added + removed + modified
                points.append("表字段变更：{}".format("、".join(fields[:5])))
        ann = _detect_annotation_changes(changed_lines)
        if ann and "表字段变更" not in str(points):
            points.append(ann)
        if not points:
            points.append("数据访问变更")

    # ---- 公共层/枚举/常量：其他变更 ----
    elif layer in ("common_util", "common_enum", "common_const", "common_model"):
        points.append("公共组件变更")

    # ---- 兜底 ----
    if not points:
        add_count = sum(1 for l in changed_lines if l.startswith("+"))
        del_count = sum(1 for l in changed_lines if l.startswith("-"))
        points.append("其他变更（+{} -{} 行）".format(add_count, del_count))

    return points


def _categorize_field_changes(changed_lines):
    """
    分类字段变更，返回 (pure_added, pure_removed, modified) 三个列表。

    字段声明模式（private/protected Type name）优先级高于 setter 模式：
    - 若字段声明在 - 行出现（声明被删除），即使 setter 在 + 行也匹配了同名字，
      仍判为"移除"，因为声明删除才是字段真正的增删。
    - setter 模式仅补充 field 声明未覆盖的赋值/调用变更。
    """
    # 字段声明匹配（高优先级）
    decl_added = {}     # {field_name: value}
    decl_removed = {}   # {field_name: value}
    # setter 调用匹配（低优先级，仅补充）
    setter_added = {}
    setter_removed = {}

    field_decl_pattern = re.compile(
        r'(?:private|protected)\s+(\S+)\s+(\w+)\s*(?:=\s*([^;]+))?\s*;'
    )
    setter_pattern = re.compile(r'\.set([A-Z]\w*)\(([^)]*)\)')

    for line in changed_lines:
        content = line[1:].strip()
        match = field_decl_pattern.search(content)
        if match:
            field_type = match.group(1)
            field_name = match.group(2)
            field_value = match.group(3) or ""
            if field_type not in ("static", "final", "return", "throw"):
                if line.startswith("+"):
                    decl_added[field_name] = field_value.strip()
                elif line.startswith("-"):
                    decl_removed[field_name] = field_value.strip()
                continue
        match = setter_pattern.search(content)
        if match:
            field_name = match.group(1)[0].lower() + match.group(1)[1:]
            field_value = match.group(2).strip()
            if line.startswith("+"):
                setter_added[field_name] = field_value
            elif line.startswith("-"):
                setter_removed[field_name] = field_value

    # 合并：字段声明优先，setter 仅补充声明未覆盖的字段
    added_fields = {}
    removed_fields = {}

    # 声明匹配直接写入
    added_fields.update(decl_added)
    removed_fields.update(decl_removed)

    # setter 匹配只补充声明未出现的字段名（避免 setter 覆盖声明的增删判定）
    for name, value in setter_added.items():
        if name not in decl_added and name not in decl_removed:
            added_fields[name] = value
    for name, value in setter_removed.items():
        if name not in decl_added and name not in decl_removed:
            removed_fields[name] = value

    pure_added = []
    pure_removed = []
    modified = []

    for name in added_fields:
        if name in removed_fields:
            old_val = removed_fields[name]
            new_val = added_fields[name]
            if old_val and new_val and old_val != new_val:
                modified.append("{}（{}→{}）".format(name, old_val, new_val))
            else:
                modified.append(name)
        else:
            pure_added.append(name)

    for name in removed_fields:
        if name not in added_fields:
            pure_removed.append(name)

    return pure_added, pure_removed, modified


def _detect_signature_changes(diff_content, changed_methods=None):
    """
    检测接口方法签名变更（方法声明行的 +/- 行匹配）。

    返回: 变更了签名的方法名列表
    """
    sig_methods = set()
    method_sig_pattern = re.compile(
        r'(?:public|private|protected)\s+\S+(?:<[^>]*>)?\s+(\w+)\s*\('
    )

    # 查找在 +/- 行中同时出现方法签名的（表示签名被修改）
    added_sigs = {}
    removed_sigs = {}

    for line in diff_content.split("\n"):
        if line.startswith("+++") or line.startswith("---"):
            continue
        content = line[1:] if (line.startswith("+") or line.startswith("-")) else ""
        if not content:
            continue
        for match in method_sig_pattern.finditer(content.strip()):
            name = match.group(1)
            if name in ("if", "for", "while", "switch", "catch", "new", "return"):
                continue
            if line.startswith("+"):
                added_sigs[name] = True
            elif line.startswith("-"):
                removed_sigs[name] = True

    # 同名方法在 + 和 - 中都出现 = 签名修改
    for name in added_sigs:
        if name in removed_sigs:
            sig_methods.add(name)

    # 如果 changed_methods 提供了精确列表，交集过滤
    if changed_methods:
        sig_methods = sig_methods.intersection(set(changed_methods))

    return list(sig_methods)
