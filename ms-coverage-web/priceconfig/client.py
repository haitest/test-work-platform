# -*- coding: utf-8 -*-
"""后台 HTTP 客户端：urllib 直连，支持 form/json，三套响应包装解包，401 识别。

不依赖第三方库。所有对外请求均为只读查询（POST/GET 承载查询参数）。
"""
import json
import socket
from urllib import request as urlrequest
from urllib import parse as urlparse
from urllib.error import URLError, HTTPError

from . import config as C


def _headers(base, token, ctype):
    h = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": C.UA,
        "Origin": base,
        "Referer": base + "/",
    }
    if token:
        h["Authorization"] = "Bearer " + token
    if ctype == "json":
        h["Content-Type"] = "application/json"
    elif ctype == "get":
        pass  # GET 无请求体，不设 Content-Type
    else:
        h["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8"
    return h


def post(base, path, token, ctype, params, timeout=None):
    """执行一次 POST，返回 {http_status, json, text, transport_error}。

    不抛异常：网络/超时/非 JSON 都以字段形式返回，交由上层归类为该项失败。
    """
    if timeout is None:
        timeout = C.READ_TIMEOUT
    url = base.rstrip("/") + path
    try:
        if ctype == "json":
            body = json.dumps(params or {}, ensure_ascii=False).encode("utf-8")
        else:
            body = urlparse.urlencode(params or {}).encode("utf-8")
    except Exception as e:
        return {"http_status": None, "json": None, "text": "", "transport_error": "参数编码失败: %s" % e}

    req = urlrequest.Request(url, data=body, method="POST")
    for k, v in _headers(base, token, ctype).items():
        req.add_header(k, v)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.getcode()
    except HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace") if e.fp else ""
        except Exception:
            raw = ""
        status = e.code
    except (URLError, socket.timeout) as e:
        return {"http_status": None, "json": None, "text": "", "transport_error": "网络/超时: %s" % e}
    except Exception as e:
        return {"http_status": None, "json": None, "text": "", "transport_error": str(e)}

    parsed = None
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    return {"http_status": status, "json": parsed, "text": raw, "transport_error": None}


def get(base, path, token, params, timeout=None):
    """执行一次 GET，params 拼到 query string。返回结构同 post。"""
    if timeout is None:
        timeout = C.READ_TIMEOUT
    qs = urlparse.urlencode(params or {})
    url = base.rstrip("/") + path + (("?" + qs) if qs else "")
    req = urlrequest.Request(url, method="GET")
    for k, v in _headers(base, token, "get").items():
        req.add_header(k, v)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.getcode()
    except HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace") if e.fp else ""
        except Exception:
            raw = ""
        status = e.code
    except (URLError, socket.timeout) as e:
        return {"http_status": None, "json": None, "text": "", "transport_error": "网络/超时: %s" % e}
    except Exception as e:
        return {"http_status": None, "json": None, "text": "", "transport_error": str(e)}
    parsed = None
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    return {"http_status": status, "json": parsed, "text": raw, "transport_error": None}


_SUCCESS_CODES = ("1", "200")


def _code_ok(v):
    """把 code/state 值映射为成功与否；无法判定返回 None。

    实测：成功码既有 1 也有 200；而 0（如 timeSubsidyRule 参数错误）、
    500（如 gradePolicyCity 服务器异常）均为失败，故只认 {1, 200}。
    """
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    return str(v).strip() in _SUCCESS_CODES


def unpack(obj):
    """多套响应包装解包 -> (ok, data, message)。

    同一后台并存多种包装且成功码不统一，按以下优先级判定成功：
      1. 显式布尔 Success / success（最可靠，PascalCase 包装均带此字段）
      2. Code / code / State / state ∈ {1, 200}
      3. 无任何标识 -> 视为成功，原样返回
    数据容器按 Body / body / Data / data 顺序取首个非 None。
    鉴权失效 AjaxResult：Code==401（HTTP 状态仍 200）优先判定。
    """
    if obj is None:
        return False, None, "空响应 / 非 JSON"
    if not isinstance(obj, dict):
        return True, obj, ""

    # 鉴权失效优先判定（PascalCase Code 或小写 code 均可能）
    if obj.get("Code") == 401 or obj.get("code") == 401:
        return False, None, (obj.get("Msg") or obj.get("msg") or obj.get("Message")
                             or "登录信息失效(401)，请重新登录/粘贴 token")

    msg = (obj.get("Message") or obj.get("Msg") or obj.get("msg")
           or obj.get("message") or "")

    ok = None
    if isinstance(obj.get("Success"), bool):
        ok = obj["Success"]
    elif isinstance(obj.get("success"), bool):
        ok = obj["success"]
    if ok is None:
        for k in ("Code", "code", "State", "state"):
            if k in obj:
                r = _code_ok(obj.get(k))
                if r is not None:
                    ok = r
                    break
    if ok is None:
        # 无任何包装标识：视为成功，整包作为数据返回
        return True, obj, ""

    data = None
    for k in ("Body", "body", "Data", "data"):
        if obj.get(k) is not None:
            data = obj[k]
            break
    return ok, data, msg
