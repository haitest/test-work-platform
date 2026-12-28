const fs = require("fs");
const { JSDOM, VirtualConsole } = require("jsdom");

const html = fs.readFileSync("接口速查台.html", "utf-8");

const errors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on("error", (msg) => errors.push("[console.error] " + msg));
virtualConsole.on("jsdomError", (e) => errors.push("[jsdomError] " + e.message));

const dom = new JSDOM(html, {
  runScripts: "dangerously",
  virtualConsole,
  pretendToBeVisual: true,
});

const { window } = dom;
const { document } = window;

setTimeout(() => {
  console.log("=== 运行时验证 ===");

  // 1. 数据加载
  const data = window.__API_DATA__;
  console.log("数据加载:", data ? `OK (${data.stats.services}服务/${data.stats.facades}Facade/${data.stats.apis}接口)` : "FAIL");

  // 2. 统计渲染
  const stats = document.getElementById("stats");
  console.log("统计区:", stats && stats.textContent.trim() ? "OK -> " + stats.textContent.trim() : "FAIL(空)");

  // 3. 侧边栏导航
  const nav = document.getElementById("sidebar");
  const facets = nav ? nav.querySelectorAll(".nav-facet").length : 0;
  console.log("侧边栏 Facade 数:", facets, facets > 0 ? "OK" : "FAIL");

  // 4. 移动端 chips
  const chips = document.getElementById("navChips");
  const chipCount = chips ? chips.querySelectorAll(".chip").length : 0;
  console.log("移动端 chips 数:", chipCount, chipCount > 0 ? "OK" : "FAIL");

  // 5. 接口列表渲染（默认第一个 Facade）
  const content = document.getElementById("content");
  const cards = content ? content.querySelectorAll(".api-card").length : 0;
  console.log("默认列表接口卡片数:", cards, cards > 0 ? "OK" : "FAIL");

  // 6. 搜索功能模拟
  const input = document.getElementById("searchInput");
  input.value = "signDriver";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  const searchCards = content.querySelectorAll(".api-card").length;
  const headerText = content.querySelector(".list-header") ? content.querySelector(".list-header").textContent.trim() : "";
  console.log("搜索 'signDriver' 结果:", searchCards, "->", headerText.slice(0, 50));

  // 7. 搜索错误码
  input.value = "-2001001";
  input.dispatchEvent(new window.Event("input", { bubbles: true }));
  const errCards = content.querySelectorAll(".api-card").length;
  console.log("搜索错误码 '-2001001' 结果:", errCards, errCards > 0 ? "OK" : "FAIL");

  // 8. 点击接口进入详情
  const firstCard = content.querySelector(".api-card");
  if (firstCard) {
    firstCard.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
    const detail = content.querySelector(".detail");
    const sections = detail ? detail.querySelectorAll(".sec").length : 0;
    const cn = detail && detail.querySelector(".detail-head .cn") ? detail.querySelector(".detail-head .cn").textContent.trim() : "";
    console.log("详情渲染: 分区数=" + sections + ", 标题=" + cn.slice(0, 40), sections > 0 ? "OK" : "FAIL");
  }

  // 9. 返回列表
  const backBtn = document.getElementById("backBtn");
  if (backBtn) {
    backBtn.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
    console.log("返回列表:", content.querySelector(".api-list") ? "OK" : "FAIL");
  }

  console.log("\n=== 运行时错误 ===");
  if (errors.length) {
    errors.forEach((e) => console.log("  " + e));
  } else {
    console.log("  无错误 ✅");
  }
}, 300);
