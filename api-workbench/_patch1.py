# -*- coding: utf-8 -*-
"""整合补丁1：给 template.html 加 ?q= 自动搜索，给 build.py 加同步 lookup.html"""
import io

def patch(path, old, new, desc):
    raw = io.open(path, encoding='utf-8').read()
    c = raw.replace('\r\n', '\n')
    if old not in c:
        print('FAIL [%s] 未找到目标' % desc)
        return False
    c = c.replace(old, new, 1)
    nl = '\r\n' if '\r\n' in raw else '\n'
    io.open(path, 'w', encoding='utf-8', newline='').write(c.replace('\n', nl))
    print('OK [%s]' % desc)
    return True

# ---- 1. template.html：加 ?q= 自动搜索 ----
tpl = 'D:/qa_tools/api-workbench/template.html'
old_tpl = '''/* ===== 初始化 ===== */
function init(){
  buildFlat();
  if(FLAT.length){
    state.si = 0; state.fi = 0; state.mode = "browse";
  }
  bindEvents();
  refreshAll();
}'''
new_tpl = '''/* ===== 初始化 ===== */
function readQuery(){
  try{
    var m = location.search.match(/[?&]q=([^&]*)/);
    return m ? decodeURIComponent(m[1]) : "";
  }catch(e){ return ""; }
}

function init(){
  buildFlat();
  // 支持从 URL 参数自动搜索（与 ms-coverage-web 整合：/lookup?q=方法名）
  var q = readQuery();
  if(q){
    var input = document.getElementById("searchInput");
    input.value = q;
    state.query = q;
    state.mode = "search";
    state.currentPath = null;
  } else if(FLAT.length){
    state.si = 0; state.fi = 0; state.mode = "browse";
  }
  bindEvents();
  refreshAll();
}'''
patch(tpl, old_tpl, new_tpl, 'template.html 加 ?q= 自动搜索')

# ---- 2. build.py：加同步 lookup.html ----
bp = 'D:/qa_tools/api-workbench/build.py'
old_bp = '''out = os.path.join(here, "接口速查台.html")
open(out, "w", encoding="utf-8").write(html)
print("生成完成:", out)
print("文件大小:", round(os.path.getsize(out) / 1024, 1), "KB")'''
new_bp = '''out = os.path.join(here, "接口速查台.html")
open(out, "w", encoding="utf-8").write(html)
print("生成完成:", out)
print("文件大小:", round(os.path.getsize(out) / 1024, 1), "KB")

# 同步到 ms-coverage-web（若该目录存在，作为其 /lookup 页面）
ms_dir = "D:/qa_tools/ms-coverage-web"
if os.path.isdir(ms_dir):
    lookup = os.path.join(ms_dir, "lookup.html")
    open(lookup, "w", encoding="utf-8").write(html)
    print("已同步到:", lookup)'''
patch(bp, old_bp, new_bp, 'build.py 同步 lookup.html')
