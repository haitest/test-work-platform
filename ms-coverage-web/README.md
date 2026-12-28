# MS 场景用例覆盖分析 - 本地 Web 工具

上传流水线产出的影响分析报告，自动匹配 MeterSphere 场景用例覆盖情况。

## 快速开始

```bash
# 1. 安装依赖（仅首次）
pip install cryptography

# 2. 启动
python ms_coverage_web.py

# 3. 打开浏览器访问
# http://localhost:9527
```

## 使用步骤

1. 打开页面，点击「MeterSphere 配置」填入 accessKey / secretKey（首次需要，之后会记住）
2. 从流水线构建物下载 `impact-report.json`
3. 拖拽或点击上传文件
4. 点击「开始分析」
5. 查看覆盖结果，下载 JSON / MD 报告

## 注意事项

- 需要能访问 `metersphere.test.uupt.com:8081`（本地网络需通）
- accessKey / secretKey 找 QA 负责人获取
- 分析过程约 10-30 秒（需拉取全量 API 定义）
- 本工具只读查询 MS，不会修改/执行任何用例

## 自定义端口

```bash
python ms_coverage_web.py --port 8080
```
