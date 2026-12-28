# -*- coding: utf-8 -*-
"""
接口分析文档 → 结构化索引 JSON 解析脚本
扫描 E:/知识库/raw/接口分析文档 下所有 md 文件，
提取 服务 → Facade → 接口 三级结构，输出 api_index.json
"""
import os
import re
import json
import datetime

ROOT = r"E:\知识库\raw\接口分析文档"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_index.json")

SERVICE_NAMES = {
    "uupt-crowd-service": "人群服务",
    "uupt-middle-driver": "跑男微服务",
    "uupt-middle-driverstats-service": "跑男统计服务",
    "uupt-middle-orderprice": "计价微服务",
    "uupt-middle-orderprice-manager": "订单价格中台-管理端",
    "uupt-middle-waybillprice": "运单计价中台",
}

def strip_bom(text):
    if text and text[0] == "\ufeff":
        return text[1:]
    return text

def parse_table_lines(lines):
    """把 markdown 表格行解析成二维数组 [header, row1, row2...]，处理管道符转义"""
    rows = []
    for line in lines:
        s = line.strip()
        if not s.startswith("|"):
            continue
        body = s[1:-1] if s.endswith("|") else s[1:]
        body = body.replace("\\|", "\u0000")  # 保护转义管道符
        cells = [c.strip() for c in body.split("|")]
        cells = [c.replace("\u0000", "|").replace("`", "") for c in cells]
        # 跳过分隔行 |---|---|
        if all(re.match(r"^:?-+:?$", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows

def extract_code(text):
    """提取第一个 ``` 代码块内容（去掉语言标注）"""
    m = re.search(r"```[^\n]*\n(.*?)```", text, re.S)
    if m:
        return m.group(1).strip()
    return ""

def extract_assert_sqls(text):
    """解析「测试断言 SQL」章节，返回 [{"case": "...", "sql": "..."}]。

    兼容两种格式：
    - 多用例：**TC-03（跑男账户不存在 → 空 body）**：\\n```sql ...```
      每个用例标题后跟一个代码块，按标题切分。
    - 单用例：仅一个代码块、无 TC 标题（旧格式）。
    """
    if not text:
        return []
    result = []
    # 匹配 **TC-xx（...）** 或 **TC-xx** 标题行（后面可带冒号）
    case_re = re.compile(r"^\*\*(TC[^\n]*?)\*\*[：:]?[^\n]*$", re.M)
    matches = list(case_re.finditer(text))
    if not matches:
        # 旧格式：只有一个代码块，无 TC 标题
        sql = extract_code(text)
        if sql:
            result.append({"case": "", "sql": sql})
        return result
    for i, m in enumerate(matches):
        title = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[start:end]
        sql = extract_code(seg)
        if sql:
            result.append({"case": title, "sql": sql})
    return result

def parse_api_block(block):
    """解析单个接口块（### 2.x 标题 + 内容）"""
    lines = block.split("\n")
    header = lines[0].strip()
    rest = re.sub(r"^###\s+2\.\d+\s+", "", header)
    parts = rest.rsplit(" — ", 1)
    head = parts[0]
    cn_name = parts[1].strip() if len(parts) > 1 else ""

    hm = re.match(r"^(\w+)\s+(/\S+)", head)
    method = hm.group(1) if hm else ""
    path = hm.group(2) if hm else ""
    name = path.rstrip("/").split("/")[-1] if path else ""

    # 调用方
    caller = ""
    cm = re.search(r"\*\*调用方\*\*[：:]\s*(.+)", block)
    if cm:
        caller = cm.group(1).strip()

    # 按 #### 切分子节
    sections = {}
    sec_matches = list(re.finditer(r"^####\s+(.+)$", block, re.M))
    for i, m in enumerate(sec_matches):
        title = m.group(1).strip()
        start = m.end()
        end = sec_matches[i + 1].start() if i + 1 < len(sec_matches) else len(block)
        sections[title] = block[start:end].strip()

    call_chain = extract_code(sections.get("调用链", ""))
    assert_sqls = extract_assert_sqls(sections.get("测试断言 SQL", ""))
    assert_sql = "\n\n".join(x["sql"] for x in assert_sqls)
    response_example = extract_code(sections.get("响应体示例", ""))

    request_params = parse_table_lines(sections.get("请求参数", "").split("\n"))
    test_cases = parse_table_lines(sections.get("建议用例", "").split("\n"))
    involved_tables = parse_table_lines(sections.get("涉及表", "").split("\n"))
    error_scenarios = parse_table_lines(sections.get("参数校验失败场景", "").split("\n"))

    business_logic = (sections.get("业务逻辑", "") or sections.get("核心决策逻辑", "")).strip()

    return {
        "method": method,
        "path": path,
        "name": name,
        "cnName": cn_name,
        "caller": caller,
        "callChain": call_chain,
        "requestParams": request_params,
        "testCases": test_cases,
        "involvedTables": involved_tables,
        "businessLogic": business_logic,
        "assertSql": assert_sql,
        "assertSqls": assert_sqls,
        "errorScenarios": error_scenarios,
        "responseExample": response_example,
    }

def parse_file(filepath, service_name, module=""):
    text = strip_bom(open(filepath, encoding="utf-8").read())

    title = ""
    for line in text.split("\n"):
        if line.startswith("# "):
            title = line[2:].strip()
            break

    # 头部元信息（所有 > **xx**: yy）
    meta = {}
    for line in text.split("\n"):
        m = re.match(r">\s*\*\*(.+?)\*\*[：:]\s*(.+)", line)
        if m:
            key = m.group(1).strip()
            val = m.group(2).strip()
            meta[key] = val

    # Facade 全名
    facade_full = ""
    for k in ("Facade", "Facade 接口", "Facade接口"):
        if k in meta:
            fm = re.search(r"`([^`]+)`", meta[k])
            if fm:
                facade_full = fm.group(1)
                break

    # 类名（从标题）：支持 Facade / Controller 等后缀
    facade_name = ""
    nm = re.search(r"([A-Za-z0-9]+(?:Facade|Controller))", title)
    if nm:
        facade_name = nm.group(1)
    elif facade_full:
        facade_name = facade_full.split(".")[-1]

    # 切分接口块（### 2.x 标题）
    api_blocks = []
    api_starts = [m.start() for m in re.finditer(r"^###\s+2\.\d+\s+", text, re.M)]
    for i, start in enumerate(api_starts):
        end = api_starts[i + 1] if i + 1 < len(api_starts) else len(text)
        block = text[start:end]
        # 截断到下一个 ## 二级标题
        stop = re.search(r"\n##\s+", block)
        if stop:
            block = block[:stop.start()]
        api_blocks.append(block)

    apis = [parse_api_block(b) for b in api_blocks]
    apis = [a for a in apis if a["name"]]

    return {
        "name": facade_name,
        "fullName": facade_full,
        "module": module,
        "title": title,
        "meta": meta,
        "sourceFile": os.path.basename(filepath),
        "apis": apis,
    }

def main():
    # 收集所有 md 文件
    files = []
    for dirpath, _dirs, filenames in os.walk(ROOT):
        for fn in filenames:
            if fn.lower().endswith(".md"):
                files.append(os.path.join(dirpath, fn))

    # 按服务分组（服务 = ROOT 下第一级目录；二级子目录作为「模块」，如 manager/base、manager/backend）
    services_map = {}
    for fp in files:
        rel = os.path.relpath(fp, ROOT)
        parts = rel.split(os.sep)
        service_dir = parts[0]
        module = parts[1] if len(parts) > 2 else ""
        services_map.setdefault(service_dir, []).append((fp, module))

    services = []
    for service_dir in sorted(services_map.keys()):
        facades_map = {}
        for fp, module in services_map[service_dir]:
            f = parse_file(fp, service_dir, module)
            key = (module, f["name"])
            # 去重：同模块同名 Facade 保留接口数最多的（过滤 _WB 等重复备份）
            if key not in facades_map or len(f["apis"]) > len(facades_map[key]["apis"]):
                facades_map[key] = f

        facades = [facades_map[k] for k in sorted(facades_map.keys(), key=lambda k: -len(facades_map[k]["apis"]))]
        services.append({
            "name": service_dir,
            "displayName": SERVICE_NAMES.get(service_dir, service_dir),
            "facades": facades,
        })

    # 统计
    total_apis = sum(len(f["apis"]) for s in services for f in s["facades"])

    result = {
        "generatedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sourceDir": ROOT,
        "stats": {
            "services": len(services),
            "facades": sum(len(s["facades"]) for s in services),
            "apis": total_apis,
        },
        "services": services,
    }

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)

    print("服务数:", result["stats"]["services"])
    print("Facade 数:", result["stats"]["facades"])
    print("接口总数:", result["stats"]["apis"])
    for s in services:
        for f in s["facades"]:
            print(f"  [{s['displayName']}] {f['name']}: {len(f['apis'])} 接口")
    print("输出:", OUT)
    print("文件大小:", round(os.path.getsize(OUT) / 1024, 1), "KB")

if __name__ == "__main__":
    main()
