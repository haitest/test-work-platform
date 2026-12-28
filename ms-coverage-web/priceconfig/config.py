# -*- coding: utf-8 -*-
"""计价配置查询工具的静态配置：后台域名、AppId、登录头、超时、并发。

所有值均可被 config.json 的 priceConfig 段覆盖（见 get_settings）。
本文件不含任何密钥/密码。
"""

# 两个后台域。user/merchant 只用到 city；ka 同时用到 city + ka。
DOMAINS = {
    "city": {"base": "http://city.test.uupt.com", "appid": 1002, "label": "城市后台"},
    "ka":   {"base": "http://ka-admin.test.uupt.com", "appid": 3012, "label": "大客后台"},
}

LOGIN_PATH = "/api/login/goto"

# 登录接口需要的地理/浏览器元数据头（非敏感，取自抓包样例，服务端可能校验）
LOGIN_HEADERS = {
    "X-Browse-Info": "chrome%2F158.0.0.0",
    "X-Login-CityArea": "%E9%83%91%E5%B7%9E%E5%B8%82",
    "X-Login-LocalIP": "125.40.75.28",
    "X-Login-PubIP": "125.40.75.28",
    "X-Login-X": "113.66666781724517",
    "X-Login-Y": "34.80653518532016",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20
CONCURRENCY = 8
PAGE_SIZE = 50          # 拉取配置时尽量多取，减少翻页
MAX_ROWS = 300          # 单个结果最多展示行数
MAX_COLS = 15           # 单个表格最多展示列数

# 用户类型 -> 需要的后台域 + 动态佣金 userType 取值 + 计价规则 UserType 取值
# price_usertype 对应后台 commonUserTypeOptions：0=用户 / 1=商户 / 3=大客户
USER_TYPES = {
    "user":     {"label": "用户", "domains": ["city"],       "dyn_usertype": -999, "price_usertype": 0},
    "merchant": {"label": "商户", "domains": ["city"],       "dyn_usertype": -999, "price_usertype": 1},
    "ka":       {"label": "大客", "domains": ["city", "ka"], "dyn_usertype": 3,    "price_usertype": 3},
}


def get_settings(override=None):
    """合并默认配置与 config.json 的 priceConfig 覆盖项。"""
    s = {
        "domains": {k: dict(v) for k, v in DOMAINS.items()},
        "read_timeout": READ_TIMEOUT,
        "connect_timeout": CONNECT_TIMEOUT,
        "concurrency": CONCURRENCY,
        "page_size": PAGE_SIZE,
        "max_rows": MAX_ROWS,
        "max_cols": MAX_COLS,
    }
    if isinstance(override, dict):
        dom = override.get("domains")
        if isinstance(dom, dict):
            for k, v in dom.items():
                if k in s["domains"] and isinstance(v, dict):
                    s["domains"][k].update(v)
        for key in ("read_timeout", "connect_timeout", "concurrency",
                    "page_size", "max_rows", "max_cols"):
            if override.get(key) is not None:
                s[key] = override[key]
    return s
