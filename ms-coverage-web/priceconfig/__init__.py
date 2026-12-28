# -*- coding: utf-8 -*-
"""计价配置全景查询工具（自动化测试工作台第 5 个工具）。

输入 用户类型 + userId + cityId，一键聚合展示所有计价相关后台配置，
直连城市后台 / 大客后台 HTTP 接口，不走 MCP。

模块：
- config    : 域名/AppId/超时/并发等静态配置（可被 config.json 覆盖）
- endpoints : 接口注册表（按用户类型/数据域组织，含参数模板）
- client    : 后台 HTTP 客户端（urllib + 三套响应解包）
- auth      : 双后台（city / ka）登录换 token
- aggregator: 查询编排（鉴权 -> 用户属性解析 -> 并发拉取 -> 分组聚合）
"""

__all__ = ["config", "endpoints", "client", "auth", "aggregator"]
