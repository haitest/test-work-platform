"""
MS 场景用例批量执行模块（集合报告方案）

目的：
    基于覆盖分析结果，把变更接口在当前项目中已有的场景用例
    在 MeterSphere 上批量执行，生成 MS 原生"集合报告"（setReport），
    同时汇总生成自建的聚合报告（成功/失败统计 + 失败原因 + 端点归属）。

安全说明：
    本模块是本工具唯一涉及"执行"操作的部分，与只读客户端（client.py）分离；
    仍然通过严格白名单限制：仅允许"批量执行提交"、"报告查询"、
    "环境/项目只读查询"与"报告分享生成"，不修改/删除任何用例、环境或报告。
    仅用于本地 Web 工具的线下手动操作，不接入云效流水线。

已验证的执行契约（MeterSphere v2.10.14-lts，参考 UI 实际报文）：
    提交执行  POST /api/api/automation/run/batch
              body: {"id": uuid, "ids": [场景id], "projectId": ...,
                     "config": {"reportName": "集合报告名称",
                                "mode": "serial",
                                "reportType": "setReport",      # 必须小写 setReport
                                "onSampleError": false,
                                "resourcePoolId": "<可选>",
                                "envMap": {},
                                "environmentGroupId": "",
                                "environmentType": "JSON"}}
              说明:
                - reportType 必须为 "setReport"（大写 SET_REPORT 会被静默降级为独立报告）；
                - environmentType=JSON + 空 envMap：使用场景自身配置的环境；
                - 响应 data 为单条 [{testId: "[]", reportId, runMode}]，
                  集合报告 ID 由服务端生成（不等于请求 id），以响应 reportId 为准；
                - 缺少 reportName 或 reportType 错误时会降级为各场景独立报告，代码已兜底。
    状态轮询  POST /api/api/scenario/report/plan/status/map  body: [reportId...]
              返回 {reportId: status}；运行中状态为 Running/Rerunning/RUNNING，
              终态为 Success/ERROR 等，判断时需大小写无关。
    报告摘要  GET  /api/api/scenario/report/get/{reportId}
    报告明细  GET  /api/api/scenario/report/get/detail/{reportId}
              data.content 为 JSON 字符串（需二次 json.loads）。
              集合报告 content.steps 每个元素对应一个场景：
              type=scenario, label=场景名（编码正常，可直接使用）,
              totalStatus=场景级结果, resourceId=场景ID, children=步骤明细。
              失败原因只取步骤树中第一个状态 ERROR 的叶子步骤（一步错整条失败；
              scenario 容器只递归、PENDING 未执行节点不算失败点），按优先级提取：
              ① 响应 code≠200 → 业务错误信息（响应体含 msg/Message 时）否则异常信息；
              ② code=200 但业务返回异常（code 非成功值/Success=false）→ 接口错误信息；
              ③ 响应与业务均正常 → 第一个失败断言的信息。
              注意 value.error 只是 0/1 标记；错误内容在 value.responseResult。
    环境选项  POST /api/api/automation/env/map  body: {id, ids, projectId}
              返回 {projectId: [默认环境ID]}；
              GET /api/environment/list/{projectId} 环境列表（只提取 id+name，
              config 含数据库密码等敏感信息，严禁外泄）；
              GET /api/project/get/{projectId} 反查项目中文名；
              提交时 envMap 非空（{projectId: 环境ID}）即按项目覆盖运行环境。
    分享链接  POST /api/share/generate/expired
              body: {customData: reportId, shareType: "API_REPORT"}
              返回 data.shareUrl（?shareId=x），页面链接为
              {baseUrl}/api/share-api-report?shareId=x（免登录）。
"""

import json
import socket
import time
import uuid

from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from metersphere.client import _make_signature


# 进行中的报告状态（统一转小写后比较）
RUNNING_STATES_LOWER = ("running", "rerunning")

# 单个集合报告的最大场景数（超过则拆分多个集合报告）
SUBMIT_BATCH_SIZE = 200

# 轮询间隔（秒）与整体超时（秒）
POLL_INTERVAL = 5
POLL_TIMEOUT = 1800


def _norm_status(status):
    """归一化状态值：SUCCESS -> Success，其余保持大写原文（ERROR/TIMEOUT 等）"""
    if not status:
        return "UNKNOWN"
    upper = status.upper()
    if upper == "SUCCESS":
        return "Success"
    return upper


class MeterSphereExecutorClient(object):
    """MeterSphere 场景执行客户端（含批量执行提交）。

    与只读客户端分离：仅用于线下手动批量执行。
    白名单严格限制，只允许执行提交与报告查询，禁止任何修改/删除操作。
    """

    ALLOWED_PATHS = [
        "/api/api/automation/run/batch",
        "/api/api/scenario/report/get",
        "/api/api/scenario/report/plan/status/map",
        "/api/api/automation/env/map",
        "/api/environment/list/",
        "/api/project/get/",
        "/api/share/generate/expired",
    ]

    def __init__(self, base_url, access_key, secret_key, timeout=60, max_retries=3):
        self.base_url = base_url.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.timeout = timeout
        self.max_retries = max_retries

    def _check_path_allowed(self, path):
        for allowed in self.ALLOWED_PATHS:
            if path.startswith(allowed):
                return True
        raise PermissionError(
            "安全限制：禁止访问非白名单接口 [{}]。执行模块仅允许批量执行与报告查询。".format(path)
        )

    def _make_headers(self):
        signature = _make_signature(self.access_key, self.secret_key)
        return {
            "accessKey": self.access_key,
            "signature": signature,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(self, method, path, body=None, retriable=True):
        """发起 HTTP 请求并返回 JSON。

        retriable=False 用于执行提交：避免网络超时重试导致同一批场景被重复执行。
        """
        self._check_path_allowed(path)
        url = self.base_url + path
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")

        attempts = self.max_retries if retriable else 1
        last_error = None
        for attempt in range(1, attempts + 1):
            req = Request(url, method=method, data=data)
            for k, v in self._make_headers().items():
                req.add_header(k, v)
            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", errors="replace"))
            except HTTPError as e:
                error_body = e.read().decode("utf-8", errors="replace")
                print("  [MS-EXEC] {} {} 失败: HTTP {} - {}".format(method, path, e.code, error_body[:300]))
                if 400 <= e.code < 500:
                    return None
                last_error = e
            except (socket.timeout, socket.error, URLError) as e:
                last_error = e
            except Exception as e:
                print("  [MS-EXEC] {} {} 失败: {}".format(method, path, e))
                return None

            if attempt < attempts:
                wait = 2 * attempt
                print("  [MS-EXEC] {} {} 将在 {} 秒后重试（{}/{}）...".format(
                    method, path, wait, attempt, attempts))
                time.sleep(wait)

        print("  [MS-EXEC] {} {} 失败: 重试后仍失败 - {}".format(method, path, last_error))
        return None

    def submit_run_set_report(self, scenario_ids, project_id, report_name,
                              resource_pool_id=None, env_map=None):
        """提交批量执行并生成集合报告。

        environmentType=JSON；当 env_map 提供时用其指定各项目环境，
        否则 envMap 为空 → 使用场景自身配置的环境。失败不重试。
        返回响应 dict 或 None。
        """
        config = {
            "reportName": report_name,
            "mode": "serial",
            "reportType": "setReport",
            "onSampleError": False,
            "envMap": dict(env_map) if env_map else {},
            "environmentGroupId": "",
            "environmentType": "JSON",
        }
        if resource_pool_id:
            config["resourcePoolId"] = resource_pool_id
        body = {
            "id": str(uuid.uuid4()),
            "ids": list(scenario_ids),
            "projectId": project_id,
            "triggerMode": "BATCH",
            "executeType": "Saved",
            "runMode": "SCENARIO",
            "config": config,
        }
        return self._request("POST", "/api/api/automation/run/batch", body=body, retriable=False)

    def get_status_map(self, report_ids):
        """批量查询报告状态。"""
        return self._request("POST", "/api/api/scenario/report/plan/status/map", body=list(report_ids))

    def get_report(self, report_id):
        """查询报告摘要（状态/步骤统计/通过率）。"""
        return self._request("GET", "/api/api/scenario/report/get/{}".format(report_id))

    def get_report_detail(self, report_id):
        """查询报告明细（含步骤级结果，用于场景级状态与失败原因提取）。"""
        return self._request("GET", "/api/api/scenario/report/get/detail/{}".format(report_id))

    def get_env_map(self, scenario_ids, project_id):
        """根据场景 ID 查询涉及项目及其默认环境 ID。

        返回响应 dict（data 为 {projectId: [默认环境ID]}）或 None。只读接口。
        """
        body = {
            "id": str(uuid.uuid4()),
            "ids": list(scenario_ids),
            "projectId": project_id,
        }
        return self._request("POST", "/api/api/automation/env/map", body=body)

    def list_project_environments(self, project_id):
        """查询指定项目的环境列表（含中文 name）。只读接口。

        返回响应 dict（data 为环境对象数组）或 None。
        """
        return self._request("GET", "/api/environment/list/{}".format(project_id))

    def get_project_name(self, project_id):
        """查询项目中文名称。只读接口；查询失败返回空串。"""
        resp = self._request("GET", "/api/project/get/{}".format(project_id))
        data = (resp or {}).get("data") or {}
        if isinstance(data, dict):
            return data.get("name") or ""
        return ""

    def generate_report_share(self, report_id):
        """为报告生成分享链接（与 MS UI 分享按钮同参：shareType=API_REPORT）。

        返回可直接打开的分享 URL（免登录）；失败返回空串，不抛异常。
        """
        body = {"customData": report_id, "shareType": "API_REPORT"}
        resp = self._request("POST", "/api/share/generate/expired", body=body)
        data = (resp or {}).get("data") or {}
        share_id = ""
        share_url = data.get("shareUrl") or ""
        if "shareId=" in share_url:
            share_id = share_url.split("shareId=", 1)[1]
        if not share_id:
            share_id = data.get("id") or ""
        if not share_id:
            return ""
        return "{}/api/share-api-report?shareId={}".format(self.base_url, share_id)


# ============================================================
# 场景收集
# ============================================================

def collect_executable_scenarios(report, project_id):
    """从覆盖分析结果中收集可批量执行的场景用例。

    口径与覆盖分析一致：仅执行"当前项目"的场景引用；
    多个变更端点引用同一场景时去重，只执行一次，但保留全部端点归属。

    返回:
        scenarios: [{id, num, name}]，按出现顺序去重
        scenario_endpoints: scenario_id -> [{"facade", "endpoint"}, ...]
    """
    coverage = report.get("coverage") or {}
    order = []
    meta = {}
    scenario_endpoints = {}

    for detail in coverage.get("details", []):
        facade = detail.get("facade", "") or ""
        endpoint = detail.get("endpoint", "") or ""
        for s in detail.get("scenarios", []):
            sid = s.get("id") or ""
            if not sid:
                continue
            if (s.get("project_id") or "") != project_id:
                continue
            if sid not in meta:
                meta[sid] = {
                    "id": sid,
                    "num": s.get("num") or "",
                    "name": s.get("name") or "",
                }
                order.append(sid)
                scenario_endpoints[sid] = []
            ref = {"facade": facade, "endpoint": endpoint}
            if ref not in scenario_endpoints[sid]:
                scenario_endpoints[sid].append(ref)

    return [meta[sid] for sid in order], scenario_endpoints


# ============================================================
# 环境选项查询（运行环境手动选择）
# ============================================================

def fetch_env_options(report, ms_config):
    """查询可执行场景涉及项目的环境选项，供页面手动选择运行环境。

    步骤（参考 MS UI 实际调用）：
      1. POST /api/api/automation/env/map：场景ID列表 -> {projectId: [默认环境ID]}
      2. GET /api/environment/list/{projectId}：各项目环境列表（含中文 name）

    返回:
        projects: [{project_id, project_name, default_env_id, environments: [{id, name}]}]

    注意：environment/list 返回的 config 中含数据库账号等敏感信息，
    此处只提取 id 与 name，绝不外泄其余字段。
    """
    ms_settings = ms_config.get("meterSphere", {})
    base_url = ms_settings.get("baseUrl", "")
    access_key = ms_settings.get("accessKey", "")
    secret_key = ms_settings.get("secretKey", "")
    project_id = ms_settings.get("projectId", "")

    if not all([base_url, access_key, secret_key, project_id]):
        raise ValueError("MS 配置不完整（缺少 baseUrl/accessKey/secretKey/projectId）")

    scenarios, _ = collect_executable_scenarios(report, project_id)
    if not scenarios:
        return []

    # 项目中文名：从覆盖明细的场景元数据中提取
    project_names = {}
    coverage = report.get("coverage") or {}
    for detail in coverage.get("details", []):
        for s in detail.get("scenarios", []):
            pid = s.get("project_id") or ""
            pname = s.get("project_name") or ""
            if pid and pname and pid not in project_names:
                project_names[pid] = pname

    client = MeterSphereExecutorClient(base_url, access_key, secret_key)
    scenario_ids = [s["id"] for s in scenarios]

    env_map_resp = client.get_env_map(scenario_ids, project_id)
    env_map_data = (env_map_resp or {}).get("data") or {}
    if not isinstance(env_map_data, dict):
        env_map_data = {}

    projects = []
    for pid in env_map_data:
        default_env_ids = env_map_data.get(pid) or []
        default_env_id = default_env_ids[0] if default_env_ids else ""
        environments = []
        env_resp = client.list_project_environments(pid)
        env_list = (env_resp or {}).get("data") or []
        if isinstance(env_list, list):
            for e in env_list:
                if not isinstance(e, dict):
                    continue
                environments.append({
                    "id": e.get("id") or "",
                    "name": e.get("name") or e.get("id") or "",
                })
        projects.append({
            "project_id": pid,
            "project_name": project_names.get(pid) or pid,
            "default_env_id": default_env_id,
            "environments": environments,
        })

    # 兜底：env/map 未返回当前项目时，仍查询当前项目环境列表
    if project_id not in env_map_data:
        environments = []
        env_resp = client.list_project_environments(project_id)
        env_list = (env_resp or {}).get("data") or []
        if isinstance(env_list, list):
            for e in env_list:
                if not isinstance(e, dict):
                    continue
                environments.append({
                    "id": e.get("id") or "",
                    "name": e.get("name") or e.get("id") or "",
                })
        projects.append({
            "project_id": project_id,
            "project_name": project_names.get(project_id) or project_id,
            "default_env_id": "",
            "environments": environments,
        })

    # 覆盖报告中没有项目名的（如场景引用到的外部项目），用项目接口反查中文名
    for p in projects:
        if not p.get("project_name") or p["project_name"] == p["project_id"]:
            name = client.get_project_name(p["project_id"])
            if name:
                p["project_name"] = name

    return projects


# ============================================================
# 失败原因提取
# ============================================================
# 提取策略（每条场景只取第一个失败步骤：一步出错整条用例即失败）：
#   先沿步骤树深度优先定位第一个状态为 ERROR 的"叶子步骤"
#   （type=scenario 的容器节点只递归不提取；PENDING 等未执行节点不算失败点），
#   再按以下优先级提取原因：
#     1. 接口响应 code != 200（HTTP 错误/连接异常/脚本异常）：
#        若响应体为 JSON 且含业务错误信息 → 取业务错误信息；
#        否则取异常信息（连接异常类名+消息、脚本异常消息等）；
#     2. 响应 code == 200 但业务返回异常（code 非成功值 / Success=false）：
#        取接口返回错误信息（msg/Message）；
#     3. 响应与业务返回均正常 → 取第一个失败断言的断言失败信息。
#
# 注意：node.value.error 只是 "0"/"1" 的失败标记而非错误内容；
#       错误内容在 value.responseResult（responseCode/responseMessage/body/assertions）。

# 视为失败的步骤状态（PENDING 等未执行节点不作为失败点）
FAILED_STEP_STATUSES = ("ERROR", "FAKE_ERROR")

# 常见业务成功码（跑男约定 code=1/msg=ok；部分服务为 200）
BIZ_SUCCESS_CODES = (1, "1", 200, "200")


def _node_status(node):
    """返回节点状态（大写）：优先叶子节点 value.status，回退 totalStatus。"""
    value = node.get("value")
    if isinstance(value, dict):
        st = value.get("status")
        if st:
            return str(st).upper()
    return str(node.get("totalStatus") or "").upper()


def _first_error_leaf(node, depth=0):
    """深度优先找到第一个失败叶子步骤；type=scenario 容器只递归不提取。"""
    if depth > 15 or not isinstance(node, dict):
        return None
    if (node.get("type") or "") != "scenario" and _node_status(node) in FAILED_STEP_STATUSES:
        return node
    children = node.get("children") or []
    if isinstance(children, list):
        for child in children:
            leaf = _first_error_leaf(child, depth + 1)
            if leaf is not None:
                return leaf
    return None


def _parse_body_business(body):
    """解析响应体 JSON，判断业务成功/失败，返回 (已识别, 是否业务错误, 错误描述)。

    兼容两种接口返回约定：
      - {"Success": true/false, "Message": ...}   Success 布尔值优先判断
      - {"code"/"state": ..., "msg": ...}         code 属于 BIZ_SUCCESS_CODES 视为成功
    只读取约定字段，绝不整体输出响应体内容（可能含 token 等敏感数据）。
    """
    if not isinstance(body, str) or not body.strip():
        return False, False, ""
    try:
        obj = json.loads(body)
    except Exception:
        return False, False, ""
    if not isinstance(obj, dict):
        return False, False, ""

    msg = ""
    for k in ("msg", "Msg", "message", "Message", "errmsg"):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            msg = v.strip()
            break

    success_flag = obj.get("Success", obj.get("success"))
    if isinstance(success_flag, bool):
        if success_flag:
            return True, False, ""
        return True, True, msg

    code = None
    for k in ("code", "Code", "state", "State"):
        if obj.get(k) is not None:
            code = obj.get(k)
            break
    if code is None:
        return False, False, ""
    if code in BIZ_SUCCESS_CODES:
        return True, False, ""
    if msg:
        return True, True, "{}（code={}）".format(msg, code)
    return True, True, "业务code={}".format(code)


def _first_assertion_error(rr):
    """取第一个未通过断言的失败信息（只用 content/message，不输出 script 脚本体）。"""
    assertions = rr.get("assertions") or []
    if not isinstance(assertions, list):
        return ""
    for a in assertions:
        if not isinstance(a, dict) or a.get("pass"):
            continue
        content = str(a.get("content") or "").strip()
        message = str(a.get("message") or "").strip()
        if content and message:
            return "断言失败：{}；{}".format(content[:80], message)
        return message or content
    return ""


def _extract_leaf_error(leaf):
    """按三级优先级从失败叶子步骤提取原因；节点无 value 时返回空串。"""
    value = leaf.get("value")
    if not isinstance(value, dict):
        return ""
    rr = value.get("responseResult") or {}
    if not isinstance(rr, dict):
        rr = {}
    rc = str(rr.get("responseCode") or "").strip()
    rm = str(rr.get("responseMessage") or "").strip()
    body = rr.get("body")

    # 第一级：接口响应 code 不是 200（HTTP 错误/连接异常/脚本异常）
    if rc and rc != "200":
        recognized, is_error, biz_desc = _parse_body_business(body)
        if recognized and is_error and biz_desc:
            return biz_desc[:300]
        if rc.startswith("Non HTTP response code"):
            exc_cls = rc.split(":", 1)[1].strip() if ":" in rc else rc
            rm_clean = rm
            if rm_clean.startswith("Non HTTP response message"):
                rm_clean = rm_clean.split(":", 1)[1].strip() if ":" in rm_clean else rm_clean
            return "{}: {}".format(exc_cls, rm_clean)[:300]
        if rm and rm.upper() != "OK":
            return rm[:300]
        return "HTTP {}".format(rc)

    # 第二级：响应 code 为 200，但接口业务返回异常
    if rc == "200":
        recognized, is_error, biz_desc = _parse_body_business(body)
        if recognized and is_error and biz_desc:
            return biz_desc[:300]

    # 第三级：响应与业务返回均正常 → 看断言结果
    text = _first_assertion_error(rr)
    if text:
        return text[:300]

    # 兜底：节点标记失败但无可解析信息
    if rm and rm.upper() != "OK":
        return rm[:300]
    return "步骤执行失败（无响应明细）"


def _first_error(node, depth=0):
    """按步骤顺序深度优先遍历，只返回第一个失败步骤的原因。

    一步出错整条场景即标记失败，后续步骤的错误属于噪音，不再收集。
    """
    leaf = _first_error_leaf(node, depth)
    if leaf is None:
        return ""
    return _extract_leaf_error(leaf)


def _parse_report_content(client, report_id):
    """获取报告明细并解析 content，返回 steps 列表（失败返回空列表）。"""
    try:
        result = client.get_report_detail(report_id)
    except Exception:
        return []
    if not result:
        return []
    data = result.get("data") or {}
    content_raw = data.get("content") or ""
    try:
        content = json.loads(content_raw) if isinstance(content_raw, str) else content_raw
    except Exception:
        return []
    if not isinstance(content, dict):
        return []
    steps = content.get("steps") or []
    return steps if isinstance(steps, list) else []


# ============================================================
# 端到端批量执行
# ============================================================

def run_batch_execution(report, ms_config, progress_cb=None,
                        batch_size=SUBMIT_BATCH_SIZE, poll_timeout=POLL_TIMEOUT,
                        env_map=None, env_map_names=None):
    """端到端批量执行：收集场景 → 提交集合报告执行 → 轮询状态 → 汇总结果。

    参数:
        report: 已完成覆盖分析的影响分析报告 dict（会被追加 execution 字段）
        ms_config: {"meterSphere": {baseUrl, accessKey, secretKey, projectId, resourcePoolId?}}
        progress_cb(percent, message): 进度回调
        batch_size: 单个集合报告的最大场景数（超过拆分多个集合报告）
        poll_timeout: 轮询整体超时（秒）
        env_map: {projectId: environmentId} 手动指定的运行环境；
                 为空则使用场景自身配置的环境
        env_map_names: {projectId: {"project_name", "env_name"}} 仅用于报告展示

    返回: execution dict
    """
    def _progress(percent, message):
        if progress_cb:
            try:
                progress_cb(int(percent), message)
            except Exception:
                pass

    ms_settings = ms_config.get("meterSphere", {})
    base_url = ms_settings.get("baseUrl", "")
    access_key = ms_settings.get("accessKey", "")
    secret_key = ms_settings.get("secretKey", "")
    project_id = ms_settings.get("projectId", "")
    resource_pool_id = ms_settings.get("resourcePoolId", "") or ""

    execution = {
        "enabled": False,
        "service_name": report.get("service_name", ""),
        "base_url": base_url,
        "project_id": project_id,
        "report_mode": "setReport",
        "set_reports": [],
        "env_map_names": env_map_names or {},
        "total_scenarios": 0,
        "submitted": 0,
        "submit_failed": 0,
        "success": 0,
        "error": 0,
        "timeout": 0,
        "success_rate": "0%",
        "details": [],
        "note": "",
    }

    if not all([base_url, access_key, secret_key, project_id]):
        execution["note"] = "MS 配置不完整（缺少 baseUrl/accessKey/secretKey/projectId），无法执行。"
        report["execution"] = execution
        return execution

    scenarios, scenario_endpoints = collect_executable_scenarios(report, project_id)
    if not scenarios:
        execution["note"] = "覆盖分析结果中没有当前项目可执行的场景用例。"
        report["execution"] = execution
        return execution

    client = MeterSphereExecutorClient(base_url, access_key, secret_key)

    scenario_ids = [s["id"] for s in scenarios]
    meta_by_id = dict((s["id"], s) for s in scenarios)
    total = len(scenario_ids)
    execution["total_scenarios"] = total

    ts_text = time.strftime("%Y%m%d-%H%M%S")
    base_report_name = "接口变更场景回归"
    if report.get("service_name"):
        base_report_name = "{}-{}".format(base_report_name, report["service_name"])
    base_report_name = "{}-{}".format(base_report_name, ts_text)

    started = time.time()
    print("  [MS-EXEC] 待执行场景 {} 个，集合报告名称: {}".format(total, base_report_name))
    if env_map:
        print("  [MS-EXEC] 手动指定运行环境: {}".format(json.dumps(env_map, ensure_ascii=False)))
    else:
        print("  [MS-EXEC] 未指定运行环境，使用场景自身配置的环境")

    # ---------- 1. 分批提交执行（每批一个集合报告） ----------
    set_reports = []          # [{report_id, name, scenario_ids, status}]
    individual_reports = {}   # reportId -> scenarioId（MS 降级为独立报告时的兜底）
    submit_failed_ids = []
    chunk_index = 0
    for i in range(0, total, batch_size):
        chunk = scenario_ids[i:i + batch_size]
        chunk_index += 1
        if total > batch_size:
            report_name = "{}-{}".format(base_report_name, chunk_index)
        else:
            report_name = base_report_name
        resp = client.submit_run_set_report(chunk, project_id, report_name,
                                            resource_pool_id, env_map=env_map)
        accepted = False
        if resp and isinstance(resp.get("data"), list) and resp["data"]:
            entries = resp["data"]
            if len(entries) == 1 and (entries[0].get("reportId") or ""):
                # 正常：生成一个集合报告（testId 为 "[]"）
                rid = entries[0]["reportId"]
                share_url = client.generate_report_share(rid)
                if not share_url:
                    print("  [MS-EXEC] 报告 {} 分享链接生成失败，降级为仅展示报告ID".format(rid))
                set_reports.append({
                    "report_id": rid,
                    "name": report_name,
                    "scenario_ids": list(chunk),
                    "status": "",
                    "share_url": share_url,
                })
                accepted = True
            elif len(entries) > 1:
                # 降级：MS 返回各场景独立报告
                print("  [MS-EXEC] 集合报告被降级为独立报告，按独立报告处理")
                execution["report_mode"] = "independent"
                for item in entries:
                    test_id = item.get("testId") or ""
                    rid = item.get("reportId") or ""
                    if test_id and rid and test_id in meta_by_id:
                        individual_reports[rid] = test_id
                        accepted = True
        if not accepted:
            submit_failed_ids.extend(chunk)
        done = min(i + batch_size, total)
        _progress(5 + int(20.0 * done / total), "提交执行 {}/{}...".format(done, total))

    execution["submitted"] = total - len(submit_failed_ids)
    execution["submit_failed"] = len(submit_failed_ids)
    execution["set_reports"] = set_reports

    if not set_reports and not individual_reports:
        execution["note"] = "批量执行提交失败，MS 未返回任何报告 ID。"
        report["execution"] = execution
        _progress(100, "提交失败")
        return execution

    # ---------- 2. 轮询报告状态 ----------
    _progress(30, "已提交执行，等待执行结果...")
    all_report_ids = [r["report_id"] for r in set_reports] + list(individual_reports.keys())
    status_map = {}
    pending = list(all_report_ids)
    deadline = time.time() + poll_timeout
    while pending and time.time() < deadline:
        resp = client.get_status_map(pending)
        data = (resp or {}).get("data") or {}
        still_pending = []
        for rid in pending:
            st = data.get(rid) or ""
            if st and st.lower() not in RUNNING_STATES_LOWER:
                status_map[rid] = st
            else:
                still_pending.append(rid)
        pending = still_pending
        finished_count = len(all_report_ids) - len(pending)
        pct = 30 + int(55.0 * finished_count / max(len(all_report_ids), 1))
        _progress(min(pct, 85), "执行中：{}/{} 个报告已完成...".format(finished_count, len(all_report_ids)))
        if pending:
            time.sleep(POLL_INTERVAL)
    for rid in pending:
        status_map[rid] = "TIMEOUT"
        print("  [MS-EXEC] 报告 {} 轮询超时，标记为 TIMEOUT".format(rid))
    for r in set_reports:
        r["status"] = _norm_status(status_map.get(r["report_id"], ""))

    # ---------- 3. 收集场景级结果 ----------
    _progress(88, "收集执行报告...")
    # scenario_id -> {status, name, error_message, ...}
    scenario_results = {}

    def _fill_from_steps(steps, chunk_ids):
        """从集合报告 content.steps 提取每个场景的结果（resourceId 对应场景ID）"""
        step_by_resource = {}
        for step in steps:
            if isinstance(step, dict) and step.get("resourceId"):
                step_by_resource[step["resourceId"]] = step
        for sid in chunk_ids:
            step = step_by_resource.get(sid)
            if not step:
                continue
            label = (step.get("label") or "").strip()
            first_err = ""
            for child in step.get("children", []) or []:
                first_err = _first_error(child)
                if first_err:
                    break
            scenario_results[sid] = {
                "status": _norm_status(step.get("totalStatus")),
                "name": label,
                "error_message": first_err,
            }

    idx = 0
    total_reports = len(set_reports) + len(individual_reports)
    for r in set_reports:
        idx += 1
        rid = r["report_id"]
        report_status = status_map.get(rid, "UNKNOWN")
        if report_status != "TIMEOUT":
            steps = _parse_report_content(client, rid)
            if steps:
                _fill_from_steps(steps, r["scenario_ids"])
        if idx % 3 == 0 or idx == total_reports:
            _progress(88 + int(10.0 * idx / max(total_reports, 1)),
                      "收集报告 {}/{}...".format(idx, total_reports))

    # 独立报告兜底路径（逐场景收集摘要与失败原因）
    for rid, sid in individual_reports.items():
        idx += 1
        status = status_map.get(rid, "UNKNOWN")
        item = {"status": _norm_status(status), "name": "", "error_message": ""}
        summary = client.get_report(rid)
        sdata = (summary or {}).get("data") or {}
        if isinstance(sdata, dict) and sdata:
            item["pass_rate"] = sdata.get("passRate") or ""
            item["step_total"] = sdata.get("scenarioStepTotal") or 0
            item["step_success"] = sdata.get("scenarioStepSuccess") or 0
            item["step_error"] = sdata.get("scenarioStepError") or 0
        if item["status"] != "Success":
            steps = _parse_report_content(client, rid)
            first_err = ""
            for step in steps:
                first_err = _first_error(step)
                if first_err:
                    break
            item["error_message"] = first_err
        scenario_results[sid] = item
        if idx % 3 == 0 or idx == total_reports:
            _progress(88 + int(10.0 * idx / max(total_reports, 1)),
                      "收集报告 {}/{}...".format(idx, total_reports))

    # ---------- 4. 组装明细与统计 ----------
    details = []
    success_count = 0
    error_count = 0
    timeout_count = 0
    for sid in scenario_ids:
        meta = meta_by_id.get(sid, {})
        endpoints = scenario_endpoints.get(sid, [])
        result = scenario_results.get(sid)
        if result is None:
            status = "SUBMIT_FAILED" if sid in submit_failed_ids else "UNKNOWN"
            error_message = "批量执行提交失败" if status == "SUBMIT_FAILED" else "未获取到场景执行结果"
            name = meta.get("name", "")
        else:
            status = result["status"] or "UNKNOWN"
            error_message = result.get("error_message", "")
            name = result.get("name") or meta.get("name", "")
        if status == "Success":
            success_count += 1
        elif status == "TIMEOUT":
            timeout_count += 1
        else:
            error_count += 1
        details.append({
            "scenario_id": sid,
            "num": meta.get("num", ""),
            "name": name,
            "status": status,
            "error_message": error_message,
            "endpoints": ["{}#{}".format(e.get("facade", ""), e.get("endpoint", "")) for e in endpoints],
            "endpoint_refs": endpoints,
        })

    status_order = {"ERROR": 0, "FAKE_ERROR": 0, "STOPPED": 0, "TIMEOUT": 1,
                    "SUBMIT_FAILED": 2, "UNKNOWN": 3, "Success": 4}
    details.sort(key=lambda d: (status_order.get(d["status"], 9), str(d.get("num") or "")))

    finished = time.time()
    executed = success_count + error_count + timeout_count
    rate = "0%"
    if executed > 0:
        rate = "{:.1f}%".format(success_count * 100.0 / executed)

    execution.update({
        "enabled": True,
        "started_at": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": datetime.fromtimestamp(finished).strftime("%Y-%m-%d %H:%M:%S"),
        "duration_seconds": int(finished - started),
        "success": success_count,
        "error": error_count,
        "timeout": timeout_count,
        "success_rate": rate,
        "details": details,
        "note": "批量执行完成",
    })
    report["execution"] = execution

    print("  [MS-EXEC] 批量执行完成: 共 {} 个场景，成功 {} 个，失败 {} 个，超时 {} 个，成功率 {}".format(
        total, success_count, error_count, timeout_count, rate))
    _progress(100, "批量执行完成")
    return execution


# ============================================================
# 集合报告（Markdown）
# ============================================================

def generate_execution_md(execution):
    """根据执行结果生成 Markdown 集合报告。"""
    lines = []
    lines.append("# MS 场景用例批量执行集合报告")
    lines.append("")
    lines.append("- 生成时间：{}".format(
        datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    if execution.get("service_name"):
        lines.append("- 服务名称：{}".format(execution["service_name"]))
    lines.append("- MS 项目ID：{}".format(execution.get("project_id", "")))

    # 运行环境：手动选择 or 场景自身环境
    env_names = execution.get("env_map_names") or {}
    if env_names:
        env_desc = "；".join(
            "{} → {}".format(
                (v or {}).get("project_name", pid),
                (v or {}).get("env_name", (v or {}).get("env_id", "")))
            for pid, v in env_names.items()
        )
        lines.append("- 运行环境（手动选择）：{}".format(env_desc))
    else:
        lines.append("- 运行环境：场景自身配置的环境")
    lines.append("- 执行方式：批量执行生成集合报告（失败不重试）")
    lines.append("")

    set_reports = execution.get("set_reports") or []
    if set_reports:
        lines.append("## 一、MS 集合报告")
        lines.append("")
        lines.append("| 集合报告名称 | 集合报告ID | 场景数 | 报告结果 | 查看链接 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for r in set_reports:
            share = r.get("share_url") or ""
            lines.append("| {} | {} | {} | {} | {} |".format(
                r.get("name", "-"),
                r.get("report_id", "-"),
                len(r.get("scenario_ids", [])),
                r.get("status") or "-",
                "[查看报告]({})".format(share) if share else "-",
            ))
        lines.append("")
        lines.append("> 查看链接为 MS 免登录分享链接；亦可在 MeterSphere「接口自动化-报告」中查看对应集合报告。")
        lines.append("")

    lines.append("## 二、执行总览")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append("| 待执行场景数 | {} |".format(execution.get("total_scenarios", 0)))
    lines.append("| 已提交 | {} |".format(execution.get("submitted", 0)))
    lines.append("| 提交失败 | {} |".format(execution.get("submit_failed", 0)))
    lines.append("| 执行成功 | {} |".format(execution.get("success", 0)))
    lines.append("| 执行失败 | {} |".format(execution.get("error", 0)))
    lines.append("| 轮询超时 | {} |".format(execution.get("timeout", 0)))
    lines.append("| 成功率 | {} |".format(execution.get("success_rate", "0%")))
    lines.append("| 执行耗时 | {} 秒 |".format(execution.get("duration_seconds", 0)))
    lines.append("| 开始时间 | {} |".format(execution.get("started_at", "")))
    lines.append("| 结束时间 | {} |".format(execution.get("finished_at", "")))
    lines.append("")

    def _endpoint_text(d):
        return "；".join(d.get("endpoints", [])) or "-"

    failed = [d for d in execution.get("details", []) if d["status"] != "Success"]
    passed = [d for d in execution.get("details", []) if d["status"] == "Success"]

    if failed:
        lines.append("## 三、未通过用例明细")
        lines.append("")
        lines.append("| 编号 | 场景名称 | 状态 | 失败原因 | 关联变更端点 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for d in failed:
            lines.append("| {} | {} | {} | {} | {} |".format(
                d.get("num") or "-",
                d.get("name") or "-",
                d.get("status", ""),
                (d.get("error_message") or "无").replace("|", "\\|"),
                _endpoint_text(d).replace("|", "\\|"),
            ))
        lines.append("")

    if passed:
        lines.append("## 四、通过用例列表")
        lines.append("")
        lines.append("| 编号 | 场景名称 | 关联变更端点 |")
        lines.append("| --- | --- | --- |")
        for d in passed:
            lines.append("| {} | {} | {} |".format(
                d.get("num") or "-",
                d.get("name") or "-",
                _endpoint_text(d).replace("|", "\\|"),
            ))
        lines.append("")

    lines.append("## 五、用例与变更端点归属")
    lines.append("")
    lines.append("| 编号 | 场景名称 | 执行结果 | 关联变更端点 |")
    lines.append("| --- | --- | --- | --- |")
    for d in execution.get("details", []):
        lines.append("| {} | {} | {} | {} |".format(
            d.get("num") or "-",
            d.get("name") or "-",
            d.get("status", ""),
            _endpoint_text(d).replace("|", "\\|"),
        ))
    lines.append("")

    return "\n".join(lines)
