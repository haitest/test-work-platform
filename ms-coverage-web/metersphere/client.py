"""
MeterSphere v2.x API 只读客户端

安全约束：
- 仅允许调用查询类接口（list/get/reference）
- 禁止调用任何写/改/删/执行接口
- 通过 ALLOWED_PATHS 白名单硬性限制
- 鉴权使用 accessKey + AES-CBC-PKCS7 签名

依赖：
- 核心流程仅使用 Python 标准库
- MeterSphere 鉴权需要 AES 加密，优先使用 cryptography；
  若未安装则给出友好提示并跳过 MS 覆盖分析（不影响主流程）
"""

import base64
import json
import socket
import time
import uuid

from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from concurrent.futures import ThreadPoolExecutor, as_completed


class MeterSphereAuthError(Exception):
    """MeterSphere 鉴权失败或加密库缺失"""
    pass


def _get_crypto_backend():
    """获取 AES 加密后端，优先 cryptography。"""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.padding import PKCS7
        return "cryptography", (Cipher, algorithms, modes, PKCS7)
    except ImportError:
        return None, None


def _make_signature(access_key, secret_key):
    """生成 MS v2 OpenAPI 签名：AES-CBC-PKCS7(Base64)。"""
    backend, libs = _get_crypto_backend()
    if backend is None:
        raise MeterSphereAuthError(
            "缺少 AES 加密库（cryptography），无法生成 MeterSphere 签名。"
            "请执行: pip install cryptography，或在无 MS 覆盖分析模式下运行。"
        )

    Cipher, algorithms, modes, PKCS7 = libs
    ts = str(int(round(time.time() * 1000)))
    nonce = str(uuid.uuid4())
    combo = "{}|{}|{}".format(access_key, nonce, ts)

    cipher = Cipher(
        algorithms.AES(secret_key.encode("utf-8")),
        modes.CBC(access_key.encode("utf-8")),
    )
    encryptor = cipher.encryptor()
    padder = PKCS7(128).padder()
    padded = padder.update(combo.encode("utf-8")) + padder.finalize()
    ct = encryptor.update(padded) + encryptor.finalize()
    signature = base64.b64encode(ct).decode("utf-8")
    return signature


class MeterSphereClient:
    """MeterSphere 只读 API 客户端（v2 accessKey + 签名鉴权）"""

    # 白名单：仅允许访问以下路径前缀（外部 URL 已含 /api 上下文前缀）
    ALLOWED_PATHS = [
        "/api/api/definition/list",
        "/api/api/definition/get-reference",
        "/api/api/definition/cited-scenario",
        "/api/api/automation/list",
        "/api/api/automation/scenario-details",
        "/api/api/module/list",
        "/api/api/module/tree",
        "/api/api/project",
        "/api/api/workspace",
    ]

    def __init__(self, base_url, access_key, secret_key, timeout=30, max_retries=3):
        self.base_url = base_url.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.timeout = timeout
        self.max_retries = max_retries

    def _check_path_allowed(self, path):
        """检查请求路径是否在白名单内"""
        for allowed in self.ALLOWED_PATHS:
            if path.startswith(allowed):
                return True
        raise PermissionError(
            "安全限制：禁止访问非白名单接口 [{}]。本工具仅允许只读查询操作。".format(path)
        )

    def _make_headers(self):
        """构造带签名的请求头"""
        signature = _make_signature(self.access_key, self.secret_key)
        return {
            "accessKey": self.access_key,
            "signature": signature,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(self, method, path, params=None, body=None):
        """发起 HTTP 请求并返回 JSON 数据（带简单重试）"""
        self._check_path_allowed(path)
        url = self.base_url + path

        query = ""
        if params:
            from urllib.parse import urlencode
            query = "?" + urlencode(params)

        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")

        last_error = None
        for attempt in range(1, self.max_retries + 1):
            req = Request(url + query, method=method, data=data)
            for k, v in self._make_headers().items():
                req.add_header(k, v)

            try:
                with urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", errors="replace"))
            except HTTPError as e:
                error_body = e.read().decode("utf-8", errors="replace")
                print("  [MS] {} {} 失败: HTTP {} - {}".format(method, path, e.code, error_body[:200]))
                # 4xx 不重试
                if 400 <= e.code < 500:
                    return None
                last_error = e
            except (socket.timeout, socket.error, URLError) as e:
                last_error = e
            except Exception as e:
                print("  [MS] {} {} 失败: {}".format(method, path, e))
                return None

            if attempt < self.max_retries:
                wait = 2 * attempt
                print("  [MS] {} {} 将在 {} 秒后重试（{}/{}）...".format(
                    method, path, wait, attempt, self.max_retries))
                time.sleep(wait)

        print("  [MS] {} {} 失败: 已达最大重试次数 - {}".format(method, path, last_error))
        return None

    def _get(self, path, params=None):
        return self._request("GET", path, params=params)

    def _post(self, path, body=None):
        return self._request("POST", path, body=body)

    def get_definition_list(self, project_id, page=1, page_size=100, protocol=None):
        """查询 API 定义列表（分页）"""
        payload = {
            "projectId": project_id,
            "workspaceId": "",
            "moduleIds": [],
            "filters": {},
            "orders": [{"name": "create_time", "type": "desc"}],
        }
        if protocol:
            payload["protocol"] = protocol

        path = "/api/api/definition/list/{}/{}".format(page, page_size)
        return self._post(path, payload)

    def get_all_definitions(self, project_id, protocol=None, page_size=500, progress_cb=None, max_workers=4):
        """查询项目下全部 API 定义（并发分页）。

        progress_cb(fetched_count, total_count): 每页拉取后的进度回调（可选）。
        max_workers: 分页并发线程数（>=1，为 1 时退化为顺序拉取）。
        """
        definitions = []
        first = self.get_definition_list(project_id, 1, page_size, protocol)
        if not first or not first.get("success", True):
            return definitions

        data = first.get("data", {})
        items = data.get("listObject", [])
        definitions.extend(items)
        total = data.get("itemCount", 0) or 0

        if progress_cb:
            try:
                progress_cb(len(definitions), total)
            except Exception:
                pass

        if not items or total <= 0:
            # 无 itemCount 时退化为顺序翻页直到空页
            page = 2
            while True:
                result = self.get_definition_list(project_id, page, page_size, protocol)
                if not result or not result.get("success", True):
                    break
                page_items = result.get("data", {}).get("listObject", [])
                if not page_items:
                    break
                definitions.extend(page_items)
                if progress_cb:
                    try:
                        progress_cb(len(definitions), total)
                    except Exception:
                        pass
                page += 1
            return definitions

        if len(definitions) >= total:
            return definitions

        pages = list(range(2, (total + page_size - 1) // page_size + 1))
        page_results = {}

        if max_workers <= 1 or len(pages) <= 1:
            for p in pages:
                page_results[p] = self.get_definition_list(project_id, p, page_size, protocol)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_map = {
                    executor.submit(self.get_definition_list, project_id, p, page_size, protocol): p
                    for p in pages
                }
                for fut in as_completed(future_map):
                    p = future_map[fut]
                    try:
                        page_results[p] = fut.result()
                    except Exception as e:
                        print("  [MS] 拉取定义第 {} 页失败: {}".format(p, e))
                        page_results[p] = None

        # 按页码顺序合并，保证结果稳定
        for p in pages:
            result = page_results.get(p)
            if result and result.get("success", True):
                definitions.extend(result.get("data", {}).get("listObject", []))
            if progress_cb:
                try:
                    progress_cb(len(definitions), total)
                except Exception:
                    pass
        return definitions

    def get_definition_reference(self, definition_id, project_id, ref_type="Copy", page=1, page_size=100):
        """
        查询某个 API 定义被哪些场景用例引用。

        参数:
            definition_id: API 定义 ID
            project_id: 项目 ID
            ref_type: 'Copy' 或 'REF'
        """
        payload = {
            "id": definition_id,
            "projectId": project_id,
            "workspaceId": "",
            "scenarioType": "API",
            "refType": ref_type,
        }
        path = "/api/api/definition/get-reference/{}/{}".format(page, page_size)
        return self._post(path, payload)

    def get_all_definition_references(self, definition_id, project_id, ref_type="Copy"):
        """查询某个 API 定义被引用的全部场景用例（自动分页）"""
        scenarios = []
        page = 1
        page_size = 100
        while True:
            result = self.get_definition_reference(definition_id, project_id, ref_type, page, page_size)
            if not result or not result.get("success", True):
                break

            data = result.get("data", {})
            items = data.get("listObject", [])
            scenarios.extend(items)

            total = data.get("itemCount", 0)
            if page * page_size >= total or not items:
                break
            page += 1
        return scenarios

    def get_cited_scenario_count(self, definition_id):
        """查询 API 定义被场景用例引用的数量"""
        return self._get("/api/api/definition/cited-scenario/{}".format(definition_id))

    def get_scenario_list(self, project_id, module_ids=None, page=1, page_size=100):
        """查询场景用例列表（分页）"""
        payload = {
            "projectId": project_id,
            "pageSize": page_size,
            "currentPage": page,
        }
        if module_ids:
            payload["moduleIds"] = module_ids
        return self._post("/api/api/automation/list/{}/{}".format(page, page_size), payload)

    def get_scenario_definition(self, scenario_id):
        """查询场景用例完整定义"""
        return self._get("/api/api/automation/scenario-details/{}".format(scenario_id))

    def get_module_list(self, project_id):
        """获取项目模块列表（扁平）"""
        return self._get("/api/api/module/list/{}".format(project_id))

    def get_module_tree(self, project_id):
        """获取项目模块树"""
        return self._get("/api/api/module/tree/{}".format(project_id))
