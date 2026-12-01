/* Interactive Frontend Controller for Gold AI Trading Agent Room */

const AGENT_PERSONAS = {
  technical: {
    role: "Market Analyst",
    deskLabel: "Market watch (MTF)",
    color: "#3aa0d8",
    hat: "🎧",
    propLeft: "☕",
    propRight: "🪴",
  },
  neural_network: {
    role: "AI Strategist",
    deskLabel: "Neural Network desk",
    color: "#5bb963",
    hat: "🧠",
    propLeft: "📜",
    propRight: "🪴",
  },
  fundamental: {
    role: "Research Analyst",
    deskLabel: "Fundamental & News",
    color: "#6b7fd7",
    hat: "👓",
    propLeft: "📚",
    propRight: "🪴",
  },
  intermarket: {
    role: "Macro Desk Lead",
    deskLabel: "DXY / Yield / VIX",
    color: "#39b5a6",
    hat: "🏮",
    propLeft: "🌐",
    propRight: "🪴",
  },
  sentiment: {
    role: "Sentiment Scout",
    deskLabel: "Gold News NLP",
    color: "#e09b3e",
    hat: "📰",
    propLeft: "☕",
    propRight: "🪴",
  },
  volatility_session: {
    role: "Risk Manager",
    deskLabel: "Risk & Session review",
    color: "#e47b8c",
    hat: "⛑️",
    propLeft: "⏱️",
    propRight: "🪴",
  },
};

let currentDashboard = null;
let isScanning = false;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3600);
}

function updateWallClock() {
  const now = new Date();
  const sec = now.getSeconds();
  const min = now.getMinutes() + sec / 60;
  const hr = (now.getHours() % 12) + min / 60;
  const hEl = document.getElementById("clock-hour");
  const mEl = document.getElementById("clock-min");
  const sEl = document.getElementById("clock-sec");
  if (hEl) hEl.style.transform = `rotate(${hr * 30}deg)`;
  if (mEl) mEl.style.transform = `rotate(${min * 6}deg)`;
  if (sEl) sEl.style.transform = `rotate(${sec * 6}deg)`;
}

function buildMiniSparkline(candles, strokeColor) {
  if (!candles || candles.length < 3) {
    return `<polyline points="4,28 24,22 44,25 64,15 84,18 104,10" fill="none" stroke="${strokeColor}" stroke-width="2" />`;
  }
  const closes = candles.slice(-24).map((c) => c.close);
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = Math.max(max - min, 0.01);
  const pts = closes
    .map((v, idx) => {
      const x = 4 + (idx / Math.max(closes.length - 1, 1)) * 98;
      const y = 32 - ((v - min) / span) * 26;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  return `<polyline points="${pts}" fill="none" stroke="${strokeColor}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" />`;
}

function renderWallChart(candles, signal) {
  const lineEl = document.getElementById("wall-chart-line");
  const areaEl = document.getElementById("wall-chart-area");
  const lowEl = document.getElementById("wall-chart-low");
  const highEl = document.getElementById("wall-chart-high");
  const tfEl = document.getElementById("wall-chart-tf");
  if (signal && tfEl) tfEl.textContent = signal.timeframe || "M15";

  if (!candles || candles.length < 3) return;
  const slice = candles.slice(-40);
  const closes = slice.map((c) => c.close);
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = Math.max(max - min, 0.01);

  lowEl.textContent = `L: ${min.toFixed(1)}`;
  highEl.textContent = `H: ${max.toFixed(1)}`;

  const coords = closes.map((v, i) => {
    const x = 6 + (i / Math.max(closes.length - 1, 1)) * 168;
    const y = 98 - ((v - min) / span) * 82;
    return [x, y];
  });

  const pts = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  lineEl.setAttribute("points", pts);

  const areaPath =
    `M ${coords[0][0].toFixed(1)},104 ` +
    coords.map(([x, y]) => `L ${x.toFixed(1)},${y.toFixed(1)}`).join(" ") +
    ` L ${coords[coords.length - 1][0].toFixed(1)},104 Z`;
  areaEl.setAttribute("d", areaPath);

  const isUp = closes[closes.length - 1] >= closes[0];
  lineEl.setAttribute("stroke", isUp ? "#228b4e" : "#c0392b");
}

function createAgentStationElement(vote, candles) {
  const persona = AGENT_PERSONAS[vote.robot_name] || {
    role: vote.display_name,
    deskLabel: vote.robot_name,
    color: "#7a95b8",
    hat: "🤖",
    propLeft: "📊",
    propRight: "🪴",
  };

  const station = document.createElement("div");
  station.className = "agent-station" + (!vote.available ? " is-offline" : "") + (isScanning ? " scanning" : "");

  let pillClass = "vote-wait";
  let pillText = "at workstation";
  let lineColor = "#68d391";

  if (!vote.available) {
    pillText = "offline / standby";
    lineColor = "#8a9aa6";
  } else if (vote.veto_trade) {
    pillClass = "vote-veto";
    pillText = "⚠ VETO AKTIF";
    lineColor = "#ff7666";
  } else if (vote.direction === "BUY") {
    pillClass = "vote-buy";
    pillText = `BUY • ${Number(vote.confidence).toFixed(0)}%`;
    lineColor = "#4ee38d";
  } else if (vote.direction === "SELL") {
    pillClass = "vote-sell";
    pillText = `SELL • ${Number(vote.confidence).toFixed(0)}%`;
    lineColor = "#ff786b";
  } else {
    pillClass = "vote-wait";
    pillText = `WAIT • ${Number(vote.confidence).toFixed(0)}%`;
    lineColor = "#f5c85b";
  }

  const scorePct = (Number(vote.score || 0) * 100).toFixed(0);
  const signedScore = Number(scorePct) >= 0 ? `+${scorePct}` : `${scorePct}`;

  station.innerHTML = `
    <div class="agent-name-tag">${persona.role}</div>
    <div class="agent-status-pill ${pillClass}">
      <span class="status-dot"></span>
      <span>${pillText}</span>
    </div>
    <div class="agent-actor-row">
      <div class="agent-chair"></div>
      <div class="agent-avatar" style="background: ${persona.color}">
        <span class="avatar-hat">${persona.hat}</span>
        <div class="avatar-eyes"><span></span><span></span></div>
        <div class="avatar-cheeks"><span></span><span></span></div>
      </div>
    </div>
    <div class="agent-desk">
      <div class="desk-surface-items">
        <span class="desk-prop">${persona.propLeft}</span>
        <div class="desk-monitor">
          <svg viewBox="0 0 106 36" preserveAspectRatio="none">
            ${buildMiniSparkline(candles, lineColor)}
          </svg>
        </div>
        <span class="desk-prop">${persona.propRight}</span>
      </div>
      <div class="desk-plaque">
        <span>${persona.deskLabel}</span>
        <span class="desk-score-chip">${vote.available ? signedScore : "NA"}</span>
      </div>
    </div>
  `;

  station.addEventListener("click", () => openAgentModal(vote, persona));
  return station;
}

function renderDesks(signal, candles) {
  const colLeft = document.getElementById("desk-col-left");
  const colRight = document.getElementById("desk-col-right");
  colLeft.innerHTML = "";
  colRight.innerHTML = "";

  const votes = (signal && signal.votes) || [];
  const half = Math.ceil(votes.length / 2);

  votes.forEach((v, idx) => {
    const el = createAgentStationElement(v, candles);
    if (idx < half) colLeft.appendChild(el);
    else colRight.appendChild(el);
  });
}

function renderDashboard(data) {
  currentDashboard = data;
  const sig = data.signal;
  const candles = data.candles || [];

  if (sig) {
    document.getElementById("hdr-price").textContent = Number(sig.current_price).toFixed(2);
    const hdrDec = document.getElementById("hdr-decision");
    hdrDec.textContent = sig.decision;
    hdrDec.className = sig.decision === "BUY" ? "badge-buy" : sig.decision === "SELL" ? "badge-sell" : "badge-wait";
    document.getElementById("hdr-confidence").textContent = `${Number(sig.final_confidence).toFixed(1)}%`;
    document.getElementById("hdr-source").textContent = sig.data_source || "--";

    // Center Table
    const tblDec = document.getElementById("tbl-decision");
    tblDec.textContent = sig.decision;
    tblDec.className = "table-decision-badge " + (sig.decision === "BUY" ? "buy" : sig.decision === "SELL" ? "sell" : "");
    document.getElementById("tbl-conf").textContent = `${Number(sig.final_confidence).toFixed(1)}%`;
    document.getElementById("tbl-probs").textContent =
      `B ${sig.buy_confidence.toFixed(0)}% • S ${sig.sell_confidence.toFixed(0)}% • W ${sig.neutral_confidence.toFixed(0)}%`;

    const autoEl = document.getElementById("tbl-auto");
    if (sig.auto_trade_allowed) {
      autoEl.textContent = "AUTO-TRADE MT5 AKTIF";
      autoEl.className = "table-auto-pill active";
    } else {
      autoEl.textContent = "MT5 DITAHAN / WAIT";
      autoEl.className = "table-auto-pill";
    }

    const rug = document.getElementById("consensus-rug");
    rug.classList.remove("glow-buy", "glow-sell");
    if (sig.decision === "BUY") rug.classList.add("glow-buy");
    if (sig.decision === "SELL") rug.classList.add("glow-sell");

    // Ticket levels
    const rl = sig.risk_levels;
    if (rl && (sig.decision === "BUY" || sig.decision === "SELL")) {
      document.getElementById("tkt-entry").textContent = rl.entry.toFixed(2);
      document.getElementById("tkt-sl").textContent = rl.stop_loss.toFixed(2);
      document.getElementById("tkt-rr").textContent = `${rl.atr_value.toFixed(1)} / 1:${rl.tp2_rr.toFixed(1)}`;
      document.getElementById("tkt-tp1").textContent = rl.tp1.toFixed(2);
      document.getElementById("tkt-tp2").textContent = rl.tp2.toFixed(2);
      document.getElementById("tkt-tp3").textContent = rl.tp3.toFixed(2);
    } else if (rl) {
      document.getElementById("tkt-entry").textContent = rl.entry.toFixed(2);
      document.getElementById("tkt-sl").textContent = "WAIT";
      document.getElementById("tkt-rr").textContent = `ATR ${rl.atr_value.toFixed(1)}`;
      document.getElementById("tkt-tp1").textContent = `S ${rl.support_level.toFixed(1)}`;
      document.getElementById("tkt-tp2").textContent = "--";
      document.getElementById("tkt-tp3").textContent = `R ${rl.resistance_level.toFixed(1)}`;
    }

    document.getElementById("bar-buy").style.width = `${sig.buy_confidence}%`;
    document.getElementById("bar-wait").style.width = `${sig.neutral_confidence}%`;
    document.getElementById("bar-sell").style.width = `${sig.sell_confidence}%`;
    document.getElementById("tkt-note").textContent = sig.summary_text || "";

    document.getElementById("office-status-plaque").textContent =
      `TRADING AGENTKU • ${sig.decision} (${sig.final_confidence.toFixed(1)}%)`;

    document.getElementById("mt5-gate-status").textContent = sig.auto_trade_allowed
      ? "SIAP EKSEKUSI"
      : sig.blocked_reason || "Menunggu";
    document.getElementById("last-updated-ts").textContent = new Date(sig.timestamp_utc).toLocaleTimeString("id-ID");

    renderDesks(sig, candles);
    renderWallChart(candles, sig);
  }

  // NN metrics
  const nn = data.nn_metrics || {};
  document.getElementById("nn-status").textContent = data.nn_ready ? "Aktif (Siap Prediksi)" : "Belum Dilatih";
  document.getElementById("nn-val-acc").textContent = nn.val_accuracy_pct ? `${nn.val_accuracy_pct}%` : "--";
  document.getElementById("nn-dir-acc").textContent = nn.directional_accuracy_pct ? `${nn.directional_accuracy_pct}%` : "--";
  document.getElementById("nn-source").textContent = nn.data_source || "--";

  // Bridge info
  if (data.bridge_info) {
    document.getElementById("mt5-http-url").textContent = data.bridge_info.http_url;
    document.getElementById("mt5-common-file").textContent = data.bridge_info.common_file;
  }

  // History
  const histEl = document.getElementById("signal-history-list");
  const hist = data.history || [];
  if (hist.length === 0) {
    histEl.innerHTML = `<div class="muted">Belum ada riwayat sinyal.</div>`;
  } else {
    histEl.innerHTML = hist
      .slice(0, 8)
      .map((item) => {
        const cls = item.decision === "BUY" ? "txt-green" : item.decision === "SELL" ? "txt-red" : "";
        const t = new Date(item.timestamp_utc).toLocaleTimeString("id-ID");
        return `
          <div class="history-item">
            <span><strong>${t}</strong> • ${item.symbol} (${item.timeframe})</span>
            <strong class="${cls}">${item.decision} ${Number(item.final_confidence).toFixed(1)}% @ ${Number(item.current_price).toFixed(2)}</strong>
          </div>
        `;
      })
      .join("");
  }
}

function openAgentModal(vote, persona) {
  document.getElementById("modal-title").textContent = `${persona.role} — ${vote.display_name}`;
  document.getElementById("modal-subtitle").textContent =
    `Arah: ${vote.direction} | Keyakinan: ${vote.confidence.toFixed(1)}% | Skor: ${(vote.score * 100).toFixed(1)}`;
  const av = document.getElementById("modal-avatar");
  av.style.background = persona.color;
  av.textContent = persona.hat;

  const detailsJson = JSON.stringify(vote.details || {}, null, 2);
  document.getElementById("modal-body").innerHTML = `
    <p><strong>Ringkasan:</strong> ${vote.summary || "-"}</p>
    <p><strong>Probabilitas:</strong> BUY ${(vote.buy_prob * 100).toFixed(1)}% | SELL ${(vote.sell_prob * 100).toFixed(1)}% | WAIT ${(vote.neutral_prob * 100).toFixed(1)}%</p>
    ${vote.veto_trade ? `<p class="txt-red"><strong>⚠ Veto Aktif:</strong> ${vote.veto_reason}</p>` : ""}
    <h4>Detail Teknis</h4>
    <pre>${detailsJson}</pre>
  `;
  document.getElementById("agent-modal").classList.remove("hidden");
}

function openConsensusModal() {
  if (!currentDashboard || !currentDashboard.signal) return;
  const sig = currentDashboard.signal;
  document.getElementById("modal-title").textContent = `Konsensus Meja Bundar — ${sig.symbol}`;
  document.getElementById("modal-subtitle").textContent = `Signal ID: ${sig.signal_id} • ${sig.timestamp_utc}`;
  const av = document.getElementById("modal-avatar");
  av.style.background = "#d49b38";
  av.textContent = "🏆";

  document.getElementById("modal-body").innerHTML = `
    <p><strong>Keputusan:</strong> ${sig.decision} (${sig.final_confidence.toFixed(1)}%)</p>
    <p><strong>Ringkasan:</strong> ${sig.summary_text}</p>
    <p><strong>Status MT5:</strong> ${sig.auto_trade_allowed ? "Siap Auto-Trade" : "Ditahan: " + sig.blocked_reason}</p>
    <h4>Payload MT5 JSON</h4>
    <pre>${JSON.stringify(sig.risk_levels || {}, null, 2)}</pre>
  `;
  document.getElementById("agent-modal").classList.remove("hidden");
}

function openRobotsModal() {
  if (!currentDashboard) return;
  const list = document.getElementById("robots-config-list");
  const robots = currentDashboard.robot_configs || [];
  list.innerHTML = robots
    .map(
      (r) => `
      <div class="robot-cfg-row">
        <input type="checkbox" class="rcfg-enabled" data-name="${r.name}" ${r.enabled ? "checked" : ""} />
        <div>
          <strong>${r.display_name}</strong>
          <div class="muted">${r.name}</div>
        </div>
        <div>
          <label class="muted">Bobot:</label>
          <input type="number" class="rcfg-weight" data-name="${r.name}" min="0.02" max="1.0" step="0.02" value="${Number(r.weight).toFixed(2)}" style="width:68px" />
        </div>
      </div>
    `
    )
    .join("");
  document.getElementById("robots-modal").classList.remove("hidden");
}

async function fetchDashboard() {
  try {
    const resp = await fetch("/api/v1/dashboard");
    if (!resp.ok) return;
    const data = await resp.json();
    renderDashboard(data);
  } catch (err) {
    console.error("Dashboard poll error:", err);
  }
}

async function triggerScan() {
  const btn = document.getElementById("btn-scan");
  btn.disabled = true;
  isScanning = true;
  document.querySelectorAll(".agent-station").forEach((el) => el.classList.add("scanning"));
  document.getElementById("office-status-plaque").textContent = "PARA AGEN SEDANG MENGANALISA...";

  try {
    const resp = await fetch("/api/v1/dashboard/scan", { method: "POST" });
    const data = await resp.json();
    isScanning = false;
    renderDashboard(data);
    showToast(`Analisa selesai: ${data.signal.decision} (${data.signal.final_confidence.toFixed(1)}%)`);
  } catch (err) {
    isScanning = false;
    showToast("Gagal menjalankan scan pasar.");
  } finally {
    btn.disabled = false;
  }
}

async function triggerTrain() {
  const btn = document.getElementById("btn-train");
  const banner = document.getElementById("train-progress-banner");
  btn.disabled = true;
  banner.textContent = "⏳ Sedang melatih PyTorch HybridGoldNet di CPU lokal...";
  banner.classList.remove("hidden");

  try {
    const resp = await fetch("/api/v1/dashboard/train", { method: "POST" });
    const res = await resp.json();
    showToast(res.message || "Training Neural Network dimulai...");
    const poll = setInterval(async () => {
      const sr = await fetch("/api/v1/dashboard/train/status");
      const st = await sr.json();
      if (!st.running) {
        clearInterval(poll);
        btn.disabled = false;
        if (st.error) {
          banner.textContent = `❌ Training gagal: ${st.error}`;
        } else {
          banner.textContent = `✅ Training selesai! Dir-Acc: ${st.last_result?.training?.directional_accuracy_pct ?? "--"}% | Winrate BT: ${st.last_result?.backtest?.win_rate_pct ?? "--"}%`;
          await fetchDashboard();
        }
      }
    }, 2500);
  } catch (err) {
    btn.disabled = false;
    banner.textContent = "❌ Gagal memulai training.";
  }
}

async function triggerTelegram() {
  try {
    const resp = await fetch("/api/v1/dashboard/telegram", { method: "POST" });
    const res = await resp.json();
    showToast(res.sent ? "✅ Sinyal dikirim ke Telegram!" : `ℹ ${res.message}`);
  } catch (err) {
    showToast("Gagal mengirim ke Telegram.");
  }
}

async function saveRobotConfigs() {
  const items = [];
  document.querySelectorAll(".rcfg-enabled").forEach((chk) => {
    const name = chk.dataset.name;
    const wInput = document.querySelector(`.rcfg-weight[data-name="${name}"]`);
    items.push({
      name,
      enabled: chk.checked,
      weight: parseFloat(wInput.value) || 0.1,
    });
  });

  try {
    const resp = await fetch("/api/v1/dashboard/robots", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ robots: items }),
    });
    const data = await resp.json();
    document.getElementById("robots-modal").classList.add("hidden");
    renderDashboard(data);
    showToast("✅ Konfigurasi robot diperbarui & analisa dijalankan ulang!");
  } catch (err) {
    showToast("Gagal menyimpan konfigurasi robot.");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  updateWallClock();
  setInterval(updateWallClock, 1000);

  document.getElementById("btn-scan").addEventListener("click", triggerScan);
  document.getElementById("btn-train").addEventListener("click", triggerTrain);
  document.getElementById("btn-telegram").addEventListener("click", triggerTelegram);
  document.getElementById("btn-robots").addEventListener("click", openRobotsModal);
  document.getElementById("round-table").addEventListener("click", openConsensusModal);

  document.getElementById("modal-close").addEventListener("click", () => {
    document.getElementById("agent-modal").classList.add("hidden");
  });
  document.getElementById("robots-modal-close").addEventListener("click", () => {
    document.getElementById("robots-modal").classList.add("hidden");
  });
  document.getElementById("btn-save-robots").addEventListener("click", saveRobotConfigs);

  fetchDashboard();
  setInterval(fetchDashboard, 10000);
});
