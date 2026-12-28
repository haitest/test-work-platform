# -*- coding: utf-8 -*-
"""把 api_index.json 内联到模板，生成最终单文件 HTML"""
import os

here = os.path.dirname(os.path.abspath(__file__))
data = open(os.path.join(here, "api_index.json"), encoding="utf-8").read()
tpl = open(os.path.join(here, "template.html"), encoding="utf-8").read()

# 防止 JSON 内容中出现 </script> 破坏 HTML（把 </ 转义为 <\/）
data_safe = data.replace("</", "<\\/")

html = tpl.replace("__API_DATA_PLACEHOLDER__", data_safe)

out = os.path.join(here, "接口速查台.html")
open(out, "w", encoding="utf-8").write(html)
print("生成完成:", out)
print("文件大小:", round(os.path.getsize(out) / 1024, 1), "KB")

# 同步到 ms-coverage-web（若该目录存在，作为其 /lookup 页面）
ms_dir = "D:/qa_tools/ms-coverage-web"
if os.path.isdir(ms_dir):
    lookup = os.path.join(ms_dir, "lookup.html")
    open(lookup, "w", encoding="utf-8").write(html)
    print("已同步到:", lookup)
