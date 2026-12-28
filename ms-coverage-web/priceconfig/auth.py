# -*- coding: utf-8 -*-
"""双后台登录换 token（城市后台 AppId=1002 / 大客后台 AppId=3012）。

登录凭据由前端在运行时传入，本模块与 config.json 均不落盘任何密码。
"""
import json
from urllib import request as urlrequest
from urllib import parse as urlparse
from urllib.error import URLError, HTTPError

from . import config as C


def _extract_token(obj):
    """从登录响应中取 AccessToken/TokenType，兼容 Data/body/根 多种容器。"""
    if not isinstance(obj, dict):
        return None, None, "响应结构异常"
    for container in (obj.get("Data"), obj.get("data"),
                      obj.get("body"), obj.get("Body"), obj):
        if isinstance(container, dict):
            tok = (container.get("AccessToken") or container.get("accessToken")
                   or container.get("Token") or container.get("token"))
            if tok:
                tt = container.get("TokenType") or container.get("tokenType")
                return tok, tt, ""
    msg = obj.get("Message") or obj.get("Msg") or obj.get("msg") or ""
    return None, None, msg


def login(domain, login_name, password, settings=None):
    """账号密码登录，返回 {ok, token, tokenType, message, raw}。"""
    settings = settings or C.get_settings()
    dom = settings["domains"].get(domain)
    if not dom:
        return {"ok": False, "message": "未知后台: %s" % domain}
    if not login_name or not password:
        return {"ok": False, "message": "请输入账号和密码"}

    base = dom["base"]
    url = base.rstrip("/") + C.LOGIN_PATH
    body = urlparse.urlencode({
        "LoginName": login_name, "PassWord": password, "AppId": dom["appid"],
    }).encode("utf-8")

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "User-Agent": C.UA,
        "Origin": base,
        "Referer": base + "/",
    }
    headers.update(C.LOGIN_HEADERS)

    req = urlrequest.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urlrequest.urlopen(req, timeout=settings["read_timeout"]) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace") if e.fp else ""
        except Exception:
            raw = ""
    except (URLError, Exception) as e:  # noqa: 网络异常统一兜底
        return {"ok": False, "message": "登录请求失败: %s" % e}

    try:
        obj = json.loads(raw)
    except Exception:
        return {"ok": False, "message": "登录响应非 JSON: %s" % raw[:200]}

    token, ttype, msg = _extract_token(obj)
    if token:
        return {"ok": True, "token": token, "tokenType": ttype or "Bearer",
                "message": "登录成功", "raw": obj}
    return {"ok": False, "message": msg or "登录失败（未取到 token，请检查账号密码）", "raw": obj}
