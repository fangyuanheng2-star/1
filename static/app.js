const targetUrl = document.getElementById("targetUrl");
const pollInterval = document.getElementById("pollInterval");
const durationHours = document.getElementById("durationHours");
const startBtn = document.getElementById("startBtn");
const configMsg = document.getElementById("configMsg");

const currentTarget = document.getElementById("currentTarget");
const activeState = document.getElementById("activeState");
const startedAt = document.getElementById("startedAt");
const endsAt = document.getElementById("endsAt");
const lastChecked = document.getElementById("lastChecked");
const totalProducts = document.getElementById("totalProducts");
const lastError = document.getElementById("lastError");
const newList = document.getElementById("newList");
const emptyTip = document.getElementById("emptyTip");

function formatDate(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString("zh-CN", { hour12: false });
}

function renderNewProducts(items) {
  newList.innerHTML = "";
  if (!items.length) {
    emptyTip.style.display = "block";
    return;
  }

  emptyTip.style.display = "none";
  items.forEach((item) => {
    const li = document.createElement("li");
    li.innerHTML = `<span class="tag">NEW</span><a href="${item.url}" target="_blank" rel="noreferrer">${item.title}</a>`;
    newList.appendChild(li);
  });
}

async function refreshStatus() {
  const res = await fetch("/api/status");
  const data = await res.json();

  const cfg = data.config || {};
  targetUrl.value = cfg.target_url || "";
  pollInterval.value = cfg.poll_interval_seconds || 90;
  durationHours.value = cfg.duration_hours || 24;

  currentTarget.textContent = cfg.target_url || "-";
  activeState.textContent = cfg.active ? "监控中" : "已停止";
  startedAt.textContent = formatDate(cfg.started_at);
  endsAt.textContent = formatDate(cfg.ends_at);

  lastChecked.textContent = formatDate(data.last_checked);
  totalProducts.textContent = data.total_products;
  lastError.textContent = data.last_error || "无";

  renderNewProducts(data.new_products || []);
}

async function updateConfig() {
  configMsg.textContent = "正在应用配置...";
  const payload = {
    target_url: targetUrl.value.trim(),
    poll_interval_seconds: Number(pollInterval.value),
    duration_hours: Number(durationHours.value),
  };

  const res = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();

  if (!data.ok) {
    configMsg.textContent = `配置失败：${data.error || "未知错误"}`;
    return;
  }

  configMsg.textContent = "配置成功，监控已重新开始。";
  await refreshStatus();
}

function setupRealtimeEvents() {
  const events = new EventSource("/events");
  events.onmessage = () => refreshStatus();
  events.onerror = () => {
    lastError.textContent = "实时连接中断，正在自动重连";
  };
}

startBtn.addEventListener("click", updateConfig);

refreshStatus();
setupRealtimeEvents();
setInterval(refreshStatus, 10_000);
