// Slippage Receipt front-end. Read-only: wallet buttons only read the public key.
const $ = (s) => document.querySelector(s);
let CONFIG = { demo_wallet: "", max_swaps: 20 };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function usd(x, sign = false) {
  if (x === null || x === undefined || isNaN(x)) return "–";
  const s = sign && x > 0 ? "+" : x < 0 ? "-" : "";
  const a = Math.abs(x);
  if (a >= 1000) return s + "$" + a.toLocaleString(undefined, { maximumFractionDigits: 0 });
  if (a >= 1) return s + "$" + a.toFixed(2);
  if (a >= 0.01) return s + "$" + a.toFixed(3);
  return s + "$" + a.toPrecision(2);
}
function num(x) {
  if (x === null || x === undefined || isNaN(x)) return "–";
  const a = Math.abs(x);
  if (a === 0) return "0";
  if (a >= 1e6) return (x / 1e6).toFixed(2) + "M";
  if (a >= 1000) return x.toLocaleString(undefined, { maximumFractionDigits: 0 });
  if (a >= 1) return x.toLocaleString(undefined, { maximumFractionDigits: 4 });
  return x.toPrecision(4);
}
function pct(x, sign = true) {
  if (x === null || x === undefined || isNaN(x)) return "–";
  return (sign && x > 0 ? "+" : "") + x.toFixed(2) + "%";
}
function short(a) { return a ? a.slice(0, 4) + "…" + a.slice(-4) : ""; }

function setStatus(html, err = false) {
  const el = $("#status");
  el.classList.remove("hidden");
  el.classList.toggle("err", err);
  el.innerHTML = html;
}
function busy(on) { ["#go", "#demo", "#sample"].forEach((s) => ($(s).disabled = on)); }

async function loadConfig() {
  try {
    CONFIG = await (await fetch("/api/config")).json();
    $("#maxn").textContent = CONFIG.max_swaps;
    if (!CONFIG.has_sample) $("#sample").classList.add("hidden");
  } catch (e) { /* page still works */ }
}

async function run(wallet) {
  wallet = (wallet || "").trim();
  if (!wallet) { setStatus("Paste a Solana wallet address first.", true); return; }
  $("#wallet").value = wallet;
  history.replaceState(null, "", "?wallet=" + encodeURIComponent(wallet));
  busy(true);
  $("#result").classList.add("hidden");
  setStatus('<span class="spin"></span>Starting…');
  try {
    const r = await fetch("/api/report?wallet=" + encodeURIComponent(wallet), { method: "POST" });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "Request failed");
    await poll(j.job);
  } catch (e) {
    setStatus(esc(e.message || e), true);
  } finally { busy(false); }
}

async function poll(job) {
  for (;;) {
    const j = await (await fetch("/api/report/" + job)).json();
    if (j.status === "done") { $("#status").classList.add("hidden"); render(j.report); return; }
    if (j.status === "error") throw new Error(j.error);
    setStatus('<span class="spin"></span>' + esc(j.progress || "Working…"));
    await new Promise((res) => setTimeout(res, 1500));
  }
}

async function showSample() {
  busy(true);
  try {
    const rep = await (await fetch("/api/sample")).json();
    $("#wallet").value = rep.wallet;
    $("#status").classList.add("hidden");
    render(rep, true);
  } catch (e) { setStatus("Saved run not available.", true); }
  finally { busy(false); }
}

function flagLabel(f) {
  return { high: "HIGH", watch: "WATCH", ok: "OK", better: "BETTER*", unpriced: "N/A", excluded: "EXCLUDED", dust: "DUST" }[f] || f;
}

function render(rep, saved = false) {
  const s = rep.summary;
  $("#meta").innerHTML = `
    <div><span>Wallet</span> <a href="https://solscan.io/account/${esc(rep.wallet)}" target="_blank" rel="noopener">${esc(short(rep.wallet))}</a></div>
    <div><span>Printed</span> ${esc(rep.generated_at)}${saved ? " (saved run)" : ""}</div>
    <div><span>Swaps found / priced</span> ${s.swaps_found} / ${s.swaps_priced}</div>
    <div><span>CoinGecko plan</span> ${esc(rep.coingecko_plan)}</div>`;

  const w = s.avg_slippage_pct_weighted;
  $("#totals").innerHTML = `
    <div class="k">Volume priced</div><div class="v">${usd(s.volume_usd)}</div>
    <div class="k">Average slippage (volume-weighted)</div><div class="v">${pct(w)}</div>
    <div class="k">Median slippage per swap</div><div class="v">${pct(s.median_slippage_pct)}</div>
    <div class="k">Worst swap</div><div class="v">${s.worst_pct !== null ? pct(s.worst_pct) : "–"}</div>
    <div class="k">Network fees + Jito tips (not in slippage)</div><div class="v">${(s.network_costs_sol || 0).toFixed(5)} SOL${s.network_costs_usd_approx ? " ≈ " + usd(s.network_costs_usd_approx) : ""}</div>
    <div class="sep"></div>
    <div class="k big">TOTAL HIDDEN COST</div><div class="v big ${s.hidden_cost_usd > 0 ? "pos" : "neg"}">${usd(s.hidden_cost_usd)}</div>
    <div class="k fine">Losing swaps only (gross)</div><div class="v fine">${usd(s.hidden_cost_gross_usd)}</div>`;

  const tb = $("#swaps tbody");
  tb.innerHTML = "";
  rep.rows.forEach((r, i) => {
    const sl = r.slippage;
    const ref = r.reference || {};
    const unit = ref.unit || "";
    const tr = document.createElement("tr");
    tr.className = "main";
    tr.innerHTML = `
      <td>${esc((r.time_utc || "").replace("T", " ").replace("Z", ""))}</td>
      <td>${num(r.sold.amount)} ${esc(r.sold.symbol)} → ${num(r.bought.amount)} ${esc(r.bought.symbol)}</td>
      <td>${esc((r.venues || []).join(" → ") || "unknown")}</td>
      <td class="num">${sl ? usd(sl.size_usd) : "–"}</td>
      <td class="num">${sl ? num(sl.fill_price) : "–"}</td>
      <td class="num">${sl ? num(sl.market_price) : "–"}</td>
      <td class="num ${sl && sl.cost_pct > 0 ? "pos" : "neg"}">${sl ? pct(sl.cost_pct) : "–"}</td>
      <td class="num ${sl && sl.cost_usd > 0 ? "pos" : "neg"}">${sl ? usd(sl.cost_usd, true) : "–"}</td>
      <td><span class="flag f-${esc(r.flag)}">${flagLabel(r.flag)}</span></td>`;
    const det = document.createElement("tr");
    det.className = "detail hidden";
    const cc = r.cross_check;
    det.innerHTML = `<td colspan="9"><div class="kv">
      <span>Transaction</span><span><a href="${esc(r.explorer)}" target="_blank" rel="noopener">${esc(short(r.signature))} on Solscan</a></span>
      <span>Prices are in</span><span>${esc(unit || "–")} (${sl ? esc(sl.method) + " method" : "not priced"})</span>
      ${ref.pool ? `<span>Reference pool</span><span><a href="https://www.geckoterminal.com/solana/pools/${esc(ref.pool)}" target="_blank" rel="noopener">${esc(ref.pool_name || short(ref.pool))}</a> (${esc(ref.dex || "")}, liquidity ${usd(ref.pool_liquidity_usd)})</span>
      <span>Reference candle</span><span>close of the ${esc((ref.candle_utc || "").slice(11, 16))} UTC minute = ${num(ref.price)}; ${ref.age_s}s before the swap</span>
      <span>Swap-minute range</span><span>${ref.minute_low != null ? num(ref.minute_low) + " – " + num(ref.minute_high) + (r.in_minute_band ? " (fill inside it)" : "") : "no trades in the reference pool that minute"}</span>` : ""}
      ${ref.quote_usd ? `<span>${esc(r.quote.symbol)} in USD</span><span>${num(ref.quote_usd)} (${esc(ref.quote_usd_source)})</span>` : ""}
      ${ref.leg_prices_usd ? `<span>Leg prices (USD)</span><span>${Object.entries(ref.leg_prices_usd).map(([k, v]) => esc(k) + " " + num(v)).join(", ")}</span>` : ""}
      ${sl ? `<span>Market value given / got</span><span>${usd(sl.size_usd)} / ${usd(sl.received_usd)}</span>` : ""}
      <span>Network fee / Jito tip</span><span>${(r.network_fee_sol || 0).toFixed(6)} / ${(r.tip_sol || 0).toFixed(6)} SOL (not in slippage)</span>
      ${r.extra_sol ? `<span>SOL side-payment</span><span>${r.extra_sol.toFixed(6)} SOL (not in slippage)</span>` : ""}
      ${cc ? `<span>CoinGecko trade record</span><span>found this tx in the pool's trades: CoinGecko value ${usd(cc.coingecko_volume_usd)} vs ours ${usd(cc.our_value_usd)} (${pct(cc.value_diff_pct)}); token amount ${cc.amount_match ? "matches" : "differs (routed through several pools)"}</span>` : ""}
      ${(r.notes || []).length ? `<span>Notes</span><span>${r.notes.map(esc).join("<br>")}</span>` : ""}
    </div></td>`;
    tr.addEventListener("click", () => det.classList.toggle("hidden"));
    tb.appendChild(tr);
    tb.appendChild(det);
  });
  if (!rep.rows.length) tb.innerHTML = `<tr><td colspan="9">No swaps in the recent transactions of this wallet.</td></tr>`;

  $("#tips").innerHTML = rep.tips.map((t) => `<li>${esc(t)}</li>`).join("");
  $("#method").innerHTML = rep.method.map((t) => `<li>${esc(t)}</li>`).join("");
  $("#notes").innerHTML = (rep.notes || []).map((n) => "⚠ " + esc(n)).join("<br>");
  const u = rep.usage || {};
  const eps = Object.entries(u.coingecko_endpoints || {}).map(([k, v]) => `${esc(k)} ×${v}`).join(" · ");
  $("#usage").innerHTML = `This report: ${u.coingecko_calls ?? "?"} CoinGecko calls (${eps}), ${u.solana_rpc_calls ?? "?"} Solana RPC calls, ${u.seconds ?? "?"}s. Signatures scanned: ${rep.scan.signatures_scanned}.`;
  $("#result").classList.remove("hidden");
}

async function fromWallet(kind) {
  try {
    const p = kind === "phantom" ? window.phantom?.solana || (window.solana?.isPhantom ? window.solana : null) : window.solflare;
    if (!p) {
      window.open(kind === "phantom" ? "https://phantom.app/" : "https://solflare.com/", "_blank");
      return;
    }
    const res = await p.connect({ onlyIfTrusted: false });
    const key = (res && res.publicKey) || p.publicKey;
    if (key) { $("#wallet").value = key.toString(); run(key.toString()); }
  } catch (e) { setStatus("Wallet connection cancelled.", true); }
}

$("#go").addEventListener("click", () => run($("#wallet").value));
$("#wallet").addEventListener("keydown", (e) => { if (e.key === "Enter") run($("#wallet").value); });
$("#demo").addEventListener("click", () => run(CONFIG.demo_wallet));
$("#sample").addEventListener("click", showSample);
$("#phantom").addEventListener("click", () => fromWallet("phantom"));
$("#solflare").addEventListener("click", () => fromWallet("solflare"));

loadConfig().then(() => {
  const q = new URLSearchParams(location.search);
  if (q.get("sample")) showSample();
  else if (q.get("wallet")) run(q.get("wallet"));
});
