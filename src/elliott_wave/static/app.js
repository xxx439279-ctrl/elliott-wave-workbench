const API = "";
const chartModuleUrl = "/static/vendor/lightweight-charts-5.2.1.mjs";
const $ = (id) => document.getElementById(id);
const state = { chart: null, candleSeries: null, markerApi: null, overlaySeries: [], priceLines: [], bars: [], analysis: null, selected: null, source: null, providers: [], catalog: [], editing: [], drawMode: false, moveIndex: null, replayBase: null, replayBars: [], savedCounts: [], timeframeStack: [], timeframeEvidence: null };
const analogCache = new Map();
const analogKey = () => state.analysis && state.selected ? `${state.analysis.analysis_id}:${state.selected.candidate_id}` : "";
const selectedSymbol = () => $("symbol").value || "GC.SINA";
const qualityText = (flags) => (flags || []).map((flag)=>({vendor_continuous_contract_map_unavailable:"未提供逐合约换月映射，按供应商连续价格分析",vendor_date_assumed_utc:"供应商日线日期按UTC开始时间保存",volume_not_provided:"成交量未提供",roll_overlap_missing:"换月价差缺少重叠数据"})[flag] || flag).join("；") || "正常";

function resetAnalysis() {
  state.bars = []; state.source = null;
  $("history-start").value = "";
  state.historyOriginChosen = false;
  resetCandidateDisplay("载入所选来源的行情后运行分析。");
  if(state.candleSeries) state.candleSeries.setData([]);
  $("chart-title").textContent="等待所选来源的行情";
  $("quality-pill").textContent="等待数据";$("quality-pill").className="pill muted";
}

function setBusy(busy) {
  state.busy=busy;
  refreshControlState();
}

function refreshControlState() {
  const busy=!!state.busy, hasSnapshot=!!state.analysis, hasPoints=hasSnapshot && state.editing.length>0;
  $("ranking-mode").disabled=busy;
  $("price-scale").disabled=busy;
  renderPlanStatus();
  $("dc-thresholds").disabled=busy || $("pivot-method").value!=="directional_change";
  $("load-analogs").disabled=busy || !hasSnapshot || !state.selected || state.selected.scale==="manual";
  $("export-analogs").disabled=busy || !analogCache.has(analogKey());
  for(const id of ["provider","symbol","interval","fetch-button","analyze-button","load-cache","cached-series","history-button","history-select","replay-run","replay-next","replay-back","linked-open","linked-interval","linked-lookback","time-model","time-basis","pivot-method","pivot-windows","lookback","leading-convention","include-progress","manual-pattern","preview-count","save-count","draw-count","cancel-draw","saved-counts","load-saved-count","annotation-note","candidate-scope","pattern-filter","scale-filter"]) $(id).disabled=busy;
  $("fetch-button").disabled=busy || state.providers.find((provider)=>provider.id===$("provider").value)?.enabled===false;
  $("csv-file").disabled=busy || $("provider").value!=="csv";
  for(const id of ["start-date","end-date"]) $(id).disabled=busy;
  $("history-start").disabled=busy;
  for(const id of ["draw-count","manual-pattern","linked-open"]) $(id).disabled=busy || !hasSnapshot;
  for(const id of ["preview-count","save-count"]) $(id).disabled=busy || !hasPoints;
  for(const id of ["saved-counts","load-saved-count"]) $(id).disabled=busy || !hasSnapshot || !state.savedCounts.length;
  const replayAvailable=state.replayBase && state.replayBars.length>=12;
  for(const id of ["replay-run","replay-next","replay-back","replay-slider"]) $(id).disabled=busy || !replayAvailable;
  $("linked-back").disabled=busy || !state.timeframeStack.length;
  $("point-editor").querySelectorAll("input, button").forEach((node)=>{node.disabled=busy;});
  $("candidate-list").querySelectorAll("button").forEach((node)=>{node.disabled=busy;});
  document.querySelectorAll("[data-verdict]").forEach((button)=>{button.disabled=busy || !hasSnapshot || !state.selected || state.selected.scale==="manual";});
}

function renderProviderControls(provider) {
  $("symbol").innerHTML = provider.instruments.map((item) => `<option value="${escapeHtml(item.symbol)}">${escapeHtml(item.label)}</option>`).join("");
  const interval = $("interval").value;
  $("interval").innerHTML = provider.intervals.map((item) => `<option value="${item}">${({"1d":"日线", "4h":"4小时", "1h":"1小时"})[item]}</option>`).join("");
  $("interval").value = provider.intervals.includes(interval)?interval:provider.intervals[0];
  $("provider-description").textContent = provider.description;
  $("csv-file").disabled = provider.id !== "csv";
}

function updateProviderControls() {
  if(state.busy) return;
  const provider = state.providers.find((item) => item.id === $("provider").value);
  if (!provider) return;
  renderProviderControls(provider);
  resetAnalysis();
  constrainYahooHistory();
}

function constrainYahooHistory() {
  if($("provider").value!=="yahoo" || $("interval").value==="1d") return;
  const cutoff=new Date();cutoff.setUTCDate(cutoff.getUTCDate()-729);
  const start=new Date($("start-date").value);
  if(!Number.isFinite(start.getTime()) || start<cutoff) {
    const recent=new Date();recent.setUTCDate(recent.getUTCDate()-90);$("start-date").value=recent.toISOString().slice(0,10);
    status("Yahoo小时数据有历史长度限制，开始日期已设为最近90天，可自行缩短或调整。","success");
  }
}

async function loadProviders() {
  const result = await request("/api/providers");
  state.providers = result.providers;
  $("provider").innerHTML = result.providers.map((item) => `<option value="${item.id}" ${item.enabled ? "" : "disabled"}>${escapeHtml(item.label)}${item.enabled ? "" : "（未配置）"}</option>`).join("");
  updateProviderControls();
}

async function refreshCatalog() {
  const result = await request("/api/data/catalog");
  state.catalog = result.series;
  $("cached-series").innerHTML = '<option value="">本机已存行情</option>' + result.series.map((item, index) => `<option value="${index}">${escapeHtml(item.symbol)} · ${escapeHtml(item.interval)} · ${escapeHtml(item.source)} · ${item.count}根</option>`).join("");
}

async function loadCachedSeries() {
  if(state.busy) return;
  if ($("cached-series").value === "") return;
  const item = state.catalog[Number($("cached-series").value)];
  if(!item) throw new Error("所选缓存已不存在，请重新载入缓存目录");
  setBusy(true);
  try {
  $("provider").value = item.source.split(":")[0];
  const provider=state.providers.find((entry)=>entry.id===$("provider").value);
  if(provider) renderProviderControls(provider);
  resetAnalysis();
  $("symbol").innerHTML = `<option value="${escapeHtml(item.symbol)}">${escapeHtml(item.symbol)}</option>`;
  $("symbol").value = item.symbol;
  $("interval").value = item.interval;
  state.source = item.source;
  await loadBars();
  status("已载入本机缓存，可以运行数浪分析。", "success");
  } finally {setBusy(false);}
}

function status(message, type = "") {
  const node = $("status-message");
  node.textContent = message;
  node.className = `status-message ${type}`;
}

async function request(path, options = {}) {
  const controller=typeof AbortController!=="undefined"?new AbortController():null;
  const timer=controller?setTimeout(()=>controller.abort(),45000):null;
  try {
    const response = await fetch(`${API}${path}`, {...options,...(controller?{signal:controller.signal}:{})});
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(Array.isArray(payload.detail) ? payload.detail.map((item)=>`${item.loc?.join(".")}: ${item.msg}`).join("；") : payload.detail || `HTTP ${response.status}`);
    return payload;
  } catch(error) {
    if(error.name==="AbortError") throw new Error("请求超时，请检查网络或切换数据源；已有缓存仍可载入。");
    throw error;
  } finally {if(timer)clearTimeout(timer);}
}

function timestampToChartTime(value) {
  return Math.floor(Date.parse(value) / 1000);
}

function drawBars(bars) {
  if (!state.candleSeries || !state.chart) return;
  state.candleSeries.setData(bars.map((bar) => ({
    time: timestampToChartTime(bar.timestamp),
    open: bar.analysis_open ?? bar.open,
    high: bar.analysis_high ?? bar.high,
    low: bar.analysis_low ?? bar.low,
    close: bar.analysis_close ?? bar.close,
  })));
  state.chart.timeScale().fitContent();
  if(state.analysis?.quality_summary?.analysis_config?.history_start) {
    const count=Number($("lookback").value || 600);
    state.chart.timeScale().setVisibleLogicalRange?.({from:Math.max(0,bars.length-count),to:bars.length-1});
  }
}

function clearOverlays() {
  if (!state.chart) return;
  for (const series of state.overlaySeries) state.chart.removeSeries(series);
  state.overlaySeries = [];
  for (const line of state.priceLines) state.candleSeries.removePriceLine(line);
  state.priceLines = [];
  if (state.markerApi) state.markerApi.setMarkers([]);
}

function showCandidate(candidate, preserveEditor = false) {
  const candidateChanged = state.selected?.candidate_id !== candidate.candidate_id;
  state.selected = candidate;
  state.preferredHypothesisId=candidate.hypothesis_id || null;
  if (candidateChanged && !preserveEditor) setEditorFromCandidate(candidate);
  if (candidateChanged) {
    $("corrected-payload").value = JSON.stringify({
      pattern_type: candidate.pattern_type,
      direction: candidate.direction,
      pivots: candidate.pivots.map((pivot) => ({
        index: pivot.index,
        timestamp: pivot.timestamp,
        price: pivot.price,
        kind: pivot.kind,
      })),
    }, null, 2);
  }
  clearOverlays();
  renderExplanation(candidate);
  renderTimeframeEvidence();
  refreshControlState();
  if (!state.chart || candidate.rule?.status === "rejected") return;
  const color = candidate.direction === "up" ? "#65d2c0" : "#ee9b85";
  const points = candidate.pivots.map((pivot) => ({ time: timestampToChartTime(pivot.timestamp), value: pivot.price }));
  const line = state.chart.addSeries(window.LightweightCharts?.LineSeries || chartExports.LineSeries, {
    color, lineWidth: 3, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
  });
  line.setData(points);
  state.overlaySeries.push(line);
  if(candidate.forming_point) {
    const formingLine=state.chart.addSeries(chartExports.LineSeries,{color,lineStyle:2,lineWidth:2,priceLineVisible:false,lastValueVisible:false});
    const last=candidate.pivots.at(-1);
    formingLine.setData([{time:timestampToChartTime(last.timestamp),value:last.price},{time:timestampToChartTime(candidate.forming_point.timestamp),value:candidate.forming_point.price}]);
    state.overlaySeries.push(formingLine);
  }
  const markers = candidate.pivots.map((pivot, index) => ({
      time: timestampToChartTime(pivot.timestamp),
      position: pivot.kind === "high" ? "aboveBar" : "belowBar",
      color,
      shape: pivot.kind === "high" ? "arrowDown" : "arrowUp",
      text: candidate.degree === "main" ? `(${candidate.labels?.[index] || index})` : `${candidate.labels?.[index] || index}`,
    }));
  if(candidate.forming_point) markers.push({time:timestampToChartTime(candidate.forming_point.timestamp),position:candidate.forming_point.kind==="high"?"aboveBar":"belowBar",color,shape:"circle",text:candidate.forming_point.label});
  if ($("show-children").checked) {
    const children = (state.analysis?.wave_tree || []).filter((edge) => edge.parent_id === candidate.candidate_id).map((edge) => edge.child);
    const extension = candidate.count_evidence?.extension;
    if (extension) children.push({pattern_type:"impulse", pivots:extension.pivots, labels:["0","1","2","3","4","5"]});
    const uniqueChildren = new Map([...children, ...(candidate.components || [])].map((child)=>[`${child.pattern_type}|${child.pivots.map((point)=>`${point.timestamp}:${point.price}`).join("|")}`,child]));
    for (const child of uniqueChildren.values()) {
      const childLine = state.chart.addSeries(chartExports.LineSeries, { color: "#aaa2ec", lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      childLine.setData(child.pivots.map((pivot) => ({ time: timestampToChartTime(pivot.timestamp), value: pivot.price })));
      state.overlaySeries.push(childLine);
      child.pivots.forEach((pivot, i) => markers.push({ time: timestampToChartTime(pivot.timestamp), position: pivot.kind === "high" ? "aboveBar" : "belowBar", color: "#aaa2ec", shape: "circle", text: child.labels?.[i] || String(i) }));
    }
  }
  if (state.markerApi) state.markerApi.setMarkers(markers.sort((a,b) => a.time-b.time));
  if ($("show-projections").checked && candidate.rule.status !== "rejected") {
    const invalidation = candidate.invalidation;
    if (invalidation?.price != null) state.priceLines.push(state.candleSeries.createPriceLine({ price: invalidation.price, color: "#f07878", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "失效/边界" }));
    const review = candidate.count_evidence?.boundaries?.find((boundary) => boundary.scope === "recheck_endpoint");
    if (review && review.price !== invalidation?.price) {
      state.priceLines.push(state.candleSeries.createPriceLine({ price: review.price, color: "#75b6dd", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "端点复核" }));
    }
    const launch = candidate.count_evidence?.wave3_launch;
    if (launch && candidate.pivots.length === 3 && launch.level !== invalidation?.price && launch.level !== review?.price) {
      state.priceLines.push(state.candleSeries.createPriceLine({ price: launch.level, color: "#94b0bd", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "1 浪边界" }));
    }
    for (const projection of candidate.projections || []) {
      state.priceLines.push(state.candleSeries.createPriceLine({ price: projection.price, color: "#dfb969", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: projection.label }));
      const path = state.chart.addSeries(chartExports.LineSeries, { color: "#dfb969", lineStyle: 2, lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
      path.setData([{ time: timestampToChartTime(projection.anchor_time), value: projection.anchor_price }, { time: timestampToChartTime(projection.time), value: projection.price }]);
      state.overlaySeries.push(path);
    }
  }
  if ($("show-channels").checked) for (const channel of candidate.channels || []) {
    const channelLine = state.chart.addSeries(chartExports.LineSeries, { color: "#648ba5", lineStyle: 2, lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
    channelLine.setData(channel.points.map((point) => ({ time: timestampToChartTime(point.time), value: point.value })));
    state.overlaySeries.push(channelLine);
  }
  document.querySelectorAll(".candidate-row").forEach((row) => row.classList.toggle("selected", row.dataset.id === candidate.candidate_id));
  renderExplanation(candidate);
}

function renderExplanation(candidate) {
  const f = candidate.features || {};
  const selection = candidate.selection || {};
  const chosenScore = Object.hasOwn(selection,"selected_score") ? selection.selected_score : f.score;
  const weights = selection.weights || {price:0.5,time:0.5,path:0};
  const metrics = [
    ["相对评分", chosenScore == null ? "—" : Number(chosenScore).toFixed(1), `价格${weights.price*100}% · 时间${weights.time*100}% · 路径${weights.path*100}%`],
    ["价格空间", f.space_score == null ? "—" : `${(f.space_score * 100).toFixed(1)}%`, `相邻比例与浪段角色 · ${f.profile || "旧版通用特征"}`],
    ["时间空间", f.time_score == null ? "—" : `${(f.time_score * 100).toFixed(1)}%`, `${({fibonacci:"斐波那契",gann:"江恩",hybrid:"斐波那契 + 江恩"})[f.time_models?.selected] || "斐波那契"} · ${f.time_models?.basis==="bars"?"K线根数":"日历时长"}，研究相对分`],
    ["特征覆盖", `${Math.round((f.coverage || 0) * 100)}%`, `${f.profile?"已观察关系占比":"旧版特征列覆盖"} · ${(f.columns || []).join(" · ")}`],
  ];
  if(selection.path_fit?.score!=null) metrics.push(["路径贴合", (selection.path_fit.score*100).toFixed(1), "实际收盘价与浪点连线 · 受限DTW"]);
  $("explanation").innerHTML = metrics.map(([label, value, detail]) =>
    `<div class="metric"><div class="metric-label">${escapeHtml(label)}</div><div class="metric-value">${escapeHtml(value)}</div><div class="metric-detail">${escapeHtml(detail)}</div></div>`
  ).join("");
  $("selection-summary").textContent=selection.policy_version?`同一候选集对照：仅价格第${selection.price_rank ?? "—"}名；价格＋时间第${selection.time_price_rank ?? "—"}名；当前第${candidate.rank || "—"}名。排名保留当前/历史及子浪支持优先级，路径贴合分不代表浪型概率。`:"此快照未记录时空排序对照。";
  $("spacetime-evidence").innerHTML='<table class="data-table"><thead><tr><th>浪段</th><th>价格幅度</th><th>耗时</th><th>幅度/耗时</th><th>收盘路径效率</th></tr></thead><tbody>'+(selection.legs || []).map((leg)=>`<tr><td>${leg.leg}</td><td>${Number(leg.amplitude).toFixed(4)}</td><td>${Number(leg.duration).toFixed(2)} ${leg.time_basis==="bars"?"根":"天"}</td><td>${leg.speed==null?"—":Number(leg.speed).toFixed(4)}</td><td>${leg.close_path_efficiency==null?"—":(leg.close_path_efficiency*100).toFixed(1)+"%"}</td></tr>`).join("")+'</tbody></table>';
  renderAnalogResults(analogCache.get(analogKey()));
  const reasons = candidate.rule?.reasons || [];
  const structuralRanking=state.analysis?.quality_summary?.analysis_config?.ranking_policy==="historical_endpoint_support_then_relative_score";
  const statusLabel = candidate.rule?.status === "provisional" ? "端点规则通过 · 内部子浪待核验" : candidate.rule?.status === "rejected" ? "硬规则拒绝" : "结构待核验";
  $("run-meta").textContent = `${statusLabel}${structuralRanking?" · 排名先比较历史子浪端点支持，再比较相对分":""}${reasons.length ? ` · ${reasons.join(" · ")}` : ""}`;
  $("rule-table").innerHTML = (candidate.rule?.checks || []).map((check) => `<tr><td>${escapeHtml(check.rule_id)}</td><td class="result-${check.result}">${({pass:"通过",fail:"违规",unknown:"待核验"})[check.result] || escapeHtml(check.result)}</td><td>${escapeHtml(JSON.stringify(check.observed))}</td><td>${escapeHtml(typeof check.expected === "string" ? check.expected : JSON.stringify(check.expected))}</td></tr>`).join("");
  $("target-summary").innerHTML = `<div class="target-item">${escapeHtml(candidate.stage || candidate.state)}</div>` + (candidate.projections || []).map((point) => `<div class="target-item">${escapeHtml(point.label)}：${Number(point.price).toFixed(2)}<br><span class="tiny-note">时间参考 ${escapeHtml(point.time_window?.join(" → ") || "")}</span></div>`).join("") + (candidate.invalidation?.price != null ? `<div class="target-item result-fail">${escapeHtml(candidate.invalidation.label)}：${Number(candidate.invalidation.price).toFixed(2)}</div>` : "");
  renderCountEvidence(candidate);
  if (candidate.target_zone) {
    const zone = candidate.target_zone;
    const card = document.createElement("div");
    card.className = "target-item";
    const zoneTime = (stamp) => stamp.replace("T", " ").slice(0, 16);
    const timeRange = zone.time_start && zone.time_end ? ` · ${zoneTime(zone.time_start)} 至 ${zoneTime(zone.time_end)}（UTC）` : "";
    card.textContent = `${zone.wave} 目标参考区间 ${Number(zone.price_min).toFixed(2)}–${Number(zone.price_max).toFixed(2)} · ${zone.price_scale === "log" ? "对数" : "算术"}尺度${timeRange}`;
    $("target-summary").appendChild(card);
  }
  $("ratio-evidence").innerHTML='<table class="data-table"><thead><tr><th>维度 / 模型 / 特征列</th><th>浪段关系</th><th>观测值</th><th>最近参考</th><th>全部测试参考</th></tr></thead><tbody>'+(f.measurements || []).map((row)=>{const value=row.measurement==="duration"?row.observed_value:row.observed_ratio;return `<tr><td>${row.family==="price"?"调整后价格":row.basis==="bars"?"K线根数":"日历时长"} · ${escapeHtml(row.model || "旧版")}/${escapeHtml(row.column || "通用斐波那契")}</td><td>${escapeHtml(row.relationship || row.swing_pair.join(" → "))}</td><td>${value==null?"待观察":Number(value).toFixed(4)}${row.measurement==="duration"?(row.unit==="bars"?" 根":" 天"):""}</td><td>${row.nearest_target==null?"—":Number(row.nearest_target).toFixed(4)}</td><td>${row.tested_targets.map((value)=>Number(value).toFixed(4)).join(", ")}</td></tr>`;}).join("")+'</tbody></table>';
  renderTimeModelEvidence(candidate);
  const subdivision=candidate.subdivision;
  $("subdivision-summary").textContent=subdivision?.grammar?`子浪端点支持 ${subdivision.supported_legs}/${subdivision.required_legs} · 约定 ${subdivision.grammar} · 深层规则尚未完全证明${subdivision.other_convention?`；另一约定 ${subdivision.other_convention.grammar} 支持 ${subdivision.other_convention.supported_legs}/${subdivision.other_convention.required_legs}`:""}`:"此计数尚无自动子浪证据";
  $("subdivision-table").innerHTML='<table class="data-table"><thead><tr><th>浪段</th><th>允许子浪家族</th><th>证据</th><th>候选</th></tr></thead><tbody>'+(subdivision?.legs || []).map((leg)=>`<tr><td>${escapeHtml(leg.label)}</td><td>${escapeHtml(leg.expected_families.join(", "))}</td><td>${leg.result==="supported"?"端点支持":"待核验"}</td><td>${escapeHtml(leg.child_id || "尚无相容分解")}${leg.incompatible_child_ids.length?`（另有${leg.incompatible_child_ids.length}个家族不符候选）`:""}</td></tr>`).join("")+'</tbody></table>';
}

function renderCountEvidence(candidate) {
  const panel = $("count-evidence");
  const {
    extension, boundaries = [], alternates = [], alternate_count = 0,
    triangle_exit: triangle, triangle_contexts: contexts = [], role_comparisons: comparisons = [],
    pending_component: pending, wave3_launch: launch, wave5_truncation: truncation, flat_borderline: borderline,
  } = candidate.count_evidence || {};
  const price = (value) => Number(value).toFixed(2);
  const extensionMarkup = extension
    ? `<p>第 ${extension.wave} 浪延伸候选 · 该段可拆成五个小浪，父浪与子浪都通过了端点规则。</p><p class="tiny-note">${extension.pivots.map((point, index) => `${index} = ${price(point.price)}`).join(" → ")}。勾选“子浪”可在图上查看。</p>`
    : "";
  const boundaryMarkup = boundaries.length
    ? `<ul>${boundaries.map((row) => `<li>${escapeHtml(row.label)} · ${escapeHtml(row.operator)} ${price(row.price)} · ${row.breached_at ? `已触发 ${escapeHtml(row.breached_at)}` : "未触发"}</li>`).join("")}</ul>`
    : "";
  const alternateMarkup = alternates.length
    ? `<details><summary>同区间备选（${alternate_count} 种，展示 ${alternates.length} 种）</summary><ul>${alternates.map((other) => {
        const status = other.needs_recount ? "端点待复核" : other.state === "developing" ? "进行中" : "端点完成";
        const name = `${other.pattern_name}${other.extended_wave ? ` · 第 ${other.extended_wave} 浪延伸` : ""} · ${status}`;
        const action = other.rank ? ` <button type="button" class="button small" data-alternate-id="${escapeHtml(other.candidate_id)}">查看此方案</button>` : "";
        const points = other.pivots.map((point) => `${escapeHtml(point.label)} = ${price(point.price)}（${escapeHtml(point.timestamp.slice(0, 16).replace("T", " "))}）`).join(" → ");
        return `<li>${escapeHtml(name)}${action}<div class="tiny-note">${points} · UTC</div></li>`;
      }).join("")}</ul></details>`
    : "";
  const direction = (value) => value === "up" ? "向上" : "向下";
  let triangleMarkup = "";
  if (triangle) {
    const exit = triangle.breakout;
    const status = exit
      ? `收盘${direction(exit.direction)}越过边界 ${price(exit.boundary)} · 可用时间 ${escapeHtml(exit.available_at)}`
      : ({watching:"等待收盘越过三角形边界", apex_reached:"两条边界已相交", window_elapsed:"观察窗口结束"})[triangle.state] || "";
    const placements = contexts.length ? contexts.map((context) => {
      const result = exit ? (exit.direction === context.expected_exit ? " · 与结构方向吻合" : " · 与结构方向相反") : "";
      return `<li>${escapeHtml(context.parent_name)} · ${escapeHtml(context.slot)} 浪之后待 ${escapeHtml(context.next_wave)} 浪 · 预期${direction(context.expected_exit)}${result}</li>`;
    }).join("") : "<li>尚未找到端点相合的父浪位置</li>";
    triangleMarkup = `<p>${triangle.running ? "B 浪越过 A 起点 · " : ""}${status}</p><ul>${placements}</ul>`;
  }
  const comparisonMarkup = comparisons.length ? `<details><summary>同类浪段的幅度与耗时</summary><ul>${comparisons.map((row) =>
    `<li>${escapeHtml(row.compared)} / ${escapeHtml(row.base)} · 幅度 ${price(row.price_ratio)} 倍 · K 线根数 ${price(row.bar_ratio)} 倍</li>`
  ).join("")}</ul></details>` : "";
  function testLabel(value) {
    return value === true ? "通过" : value === false ? "不通过" : "待核对";
  }
  const allocationMarkup = extension?.allocations?.length ? `<details><summary>复核第 1、3、5 浪的延伸位置</summary><ul>${extension.allocations.map((row) => {
    const details = [
      row.parent_rejections.length ? `父浪 ${row.parent_rejections.join("、")}` : "",
      row.child_rejections.length ? `子浪 ${row.child_rejections.join("、")}` : "",
      !row.child_advances ? "第 5 子浪未越过第 3 子浪" : "",
    ].filter(Boolean).join(" · ");
    return `<li>第 ${row.wave} 浪延伸 · 端点规则 ${testLabel(row.eligible)} · 百分比下第 3 浪检查（父浪 ${testLabel(row.parent_lengths.percent_pass)}，子浪 ${testLabel(row.child_lengths.percent_pass)}）${details ? `<div class="tiny-note">${escapeHtml(details)}</div>` : ""}</li>`;
  }).join("")}</ul></details>` : "";
  const pendingMarkup = pending ? `<p>${escapeHtml(pending.label)} 段已观察至 B · ${price(pending.last_observed.price)} · ${escapeHtml(pending.next_label)} 待确认</p>` : "";
  const launchLabels = {
    waiting: "等待收盘越过 1 浪端点", breakout: "收盘越过 1 浪端点，尚无回踩",
    retest_held: "试探边界后收盘仍在突破侧", closed_back_inside: "突破后收盘回到原区间",
    wave2_endpoint_recheck: "突破前已越过 2 浪端点，需复核 2 浪",
  };
  function eventClock(event) {
    const closed = escapeHtml(event.bar_closed_at);
    return event.bar_closed_at === event.available_at ? closed :
      `K 线收盘 ${closed} · 浪点确认后可用 ${escapeHtml(event.available_at)}`;
  }
  const launchMarkup = launch ? `<details ${candidate.pivots.length === 3 ? "open" : ""}><summary>3 浪启动观察 · 1 浪边界 ${price(launch.level)}</summary><p>${launchLabels[launch.status] || ""}${launch.retest ? ` · ${eventClock(launch.retest)}` : ""}</p>${launch.breakout ? `<p class="tiny-note">突破收盘 ${price(launch.breakout.close)} · ${eventClock(launch.breakout)} · ${launch.breakout.volume_to_wave1_median == null ? "成交量资料不足" : `成交量为 1 浪单根中位量的 ${price(launch.breakout.volume_to_wave1_median)} 倍`}</p>` : ""}</details>` : "";
  const truncationLabels = {
    waiting: "等待后续收盘", original_trend_extended: "收盘沿原方向越过 5 浪端点，反转情景待复核",
    countertrend_beyond_wave4: "反向收盘越过 4 浪端点",
  };
  const truncationMarkup = truncation ? `<p>第 5 浪未越过第 3 浪端点 · ${truncation.subwaves === "unverified" ? "五个子浪待核验" : "已找到同端点的五段子浪"}</p><p class="tiny-note">${truncationLabels[truncation.followup] || ""}${truncation.event ? ` · ${eventClock(truncation.event)}` : ""}</p>` : "";
  const lock = candidate.anchor_constraint;
  const fibonacci = lock?.taew_fib;
  const lockMarkup = lock ? `<p>采用方案 v${escapeHtml(lock.plan_version)} · 固定 ${escapeHtml(lock.locked_prefix_count)} 个端点${lock.branch_role === "post_impulse_correction" ? "，从第 5 浪端点检查后续调整" : ""}</p>${fibonacci?.applicable ? `<p class="tiny-note">算术斐波那契参考匹配 ${escapeHtml(fibonacci.passed_legs)}/${escapeHtml(fibonacci.total_legs)} 段</p>` : ""}` : "";
  const borderlineMarkup = borderline ? `<p class="tiny-note">B/A 为 ${price(borderline.b_a * 100)}%，接近平台边界（当前平台门槛 90%）。</p>` : "";
  const content = lockMarkup + extensionMarkup + allocationMarkup + launchMarkup + truncationMarkup + pendingMarkup + boundaryMarkup + triangleMarkup + comparisonMarkup + borderlineMarkup + alternateMarkup;
  panel.innerHTML = content ? `<h3>数浪证据</h3>${content}` : "";
  panel.querySelectorAll("[data-alternate-id]").forEach((button) => button.addEventListener("click", () => {
    if (state.busy) return;
    const other = state.analysis?.candidates.find((item) => item.candidate_id === button.dataset.alternateId);
    if (other) {
      const scope = $("candidate-scope");
      if (scope.value !== "all" && !(scope.value === "current" ? other.is_current : scope.value === other.state)) {
        scope.value = "all";
      }
      const family = $("pattern-filter");
      if (family.value && family.value !== other.pattern_type) family.value = other.pattern_type;
      const scale = $("scale-filter");
      if (scale.value && scale.value !== other.scale) scale.value = "";
      renderCandidates(state.analysis.candidates, other.candidate_id);
      window.document.querySelector(".candidate-row.selected")?.focus();
    }
  }));
}

function renderTimeModelEvidence(candidate) {
  const model=candidate?.features?.time_models;
  const score=(value)=>value==null?"未启用":`${(value*100).toFixed(1)}%`;
  $("time-model-summary").textContent=model?.selected?`时间模型 ${model.selected} · 单位 ${model.basis==="bars"?"已完成K线根数":"日历天"} · 斐波那契 ${score(model.fibonacci?.score)} · 江恩 ${score(model.gann?.score)}；江恩周期与比例属于可复核的研究偏好，九方格北轴仅作日期/根数参考。`:"此旧快照未记录独立的江恩时间模型。";
  $("time-reference-table").innerHTML='<table class="data-table"><thead><tr><th>方法</th><th>锚点</th><th>偏移</th><th>条件时间参考</th></tr></thead><tbody>'+(candidate?.time_references || []).map((item)=>`<tr><td>${item.method==="gann_cycle"?"江恩周期":"九方格北轴"}</td><td>${escapeHtml(item.anchor_timestamp)}</td><td>${item.offset} ${item.unit==="bars"?"根":"天"}</td><td>${item.timestamp?`${escapeHtml(item.timestamp)}（日历时点，可能休市）`:`再 ${item.remaining_bars} 根完成K线；具体日期待数据`}</td></tr>`).join("")+'</tbody></table>';
}

function analogOverlay(target, reference) {
  const combined=[...target,...reference];
  if(!combined.length || combined.some((v)=>!Number.isFinite(v))) return "";
  const minimum=Math.min(...combined), maximum=Math.max(...combined);
  const span=Math.max(maximum-minimum,0.01), width=560, height=150, pad=12;
  const points=(values)=>values.map((value,index)=>`${(pad+index*(width-2*pad)/Math.max(1,values.length-1)).toFixed(2)},${(height-pad-(value-minimum)*(height-2*pad)/span).toFixed(2)}`).join(" ");
  return `<svg viewBox="0 0 ${width} ${height}" class="analog-chart" role="img" aria-label="当前结构与历史参考的归一化收盘路径对照"><polyline fill="none" stroke="#55c8b4" stroke-width="2" points="${points(target)}"/><polyline fill="none" stroke="#e6bd81" stroke-width="2" stroke-dasharray="5 3" points="${points(reference)}"/></svg><p class="tiny-note"><span class="analog-current">实线：当前结构</span> · <span class="analog-reference">虚线：历史参考</span>；起点、幅度统一，横轴为相对进程，实际耗时另列。</p>`;
}

function renderAnalogResults(result) {
  $("analog-results").innerHTML="";
  if(!result) {
    $("analog-summary").textContent=state.selected?.scale==="manual"?"历史相似检索目前支持自动候选。":"点击“查找历史相似结构”，比较当前浪形开始之前的历史候选。";
    refreshControlState();
    return;
  }
  const labels={insufficient_history:"当前结构之前的冻结行情不足12根",no_eligible_reference:"此前没有符合条件的同家族、同方向完整候选",matched:"已找到历史参考"};
  $("analog-summary").textContent=`${labels[result.status] || result.status}。截止 ${result.cutoff}；候选 ${result.eligible_count} 个，精细比较 ${result.shortlisted_count} 个，展示 ${result.matches.length} 个不重叠参考${result.pool_truncated?`；历史候选池已达到${result.pool_limit}条上限`:""}。相似分用于结构比较，参考标签由算法生成。`;
  $("analog-results").innerHTML=result.matches.map((match,index)=>`<details class="analog-match" ${index===0?"open":""}><summary>${index+1} · ${escapeHtml(match.pattern_name)} · 相似分 ${Number(match.similarity_score).toFixed(1)} · ${escapeHtml(match.start.slice(0,10))} → ${escapeHtml(match.end.slice(0,10))}</summary>${analogOverlay(result.target_trace,match.trace)}<div class="table-scroll"><table class="data-table"><thead><tr><th>价格比例误差</th><th>时间误差</th><th>路径误差</th><th>当前/参考耗时</th><th>参考确认时间</th></tr></thead><tbody><tr><td>${Number(match.price_error).toFixed(4)}</td><td>${Number(match.time_error).toFixed(4)}</td><td>${Number(match.path_error).toFixed(4)}</td><td>${Number(match.duration_ratio).toFixed(2)} 倍</td><td>${escapeHtml(match.available_at)}</td></tr></tbody></table></div><p class="tiny-note">对比前 ${match.matched_endpoint_count} 个端点；参考共 ${match.reference_endpoint_count} 个端点。参考完整形态在当前结构开始前已确认，内部子浪仍按原规则记录。</p></details>`).join("");
  refreshControlState();
}

async function loadAnalogs() {
  if(state.busy || !state.analysis || !state.selected || state.selected.scale==="manual") return;
  const key=analogKey(), analysisId=state.analysis.analysis_id, candidateId=state.selected.candidate_id;
  if(analogCache.has(key)) {renderAnalogResults(analogCache.get(key));return;}
  setBusy(true);
  $("analog-summary").textContent="正在从冻结行情的较早区间重建参考候选并比较…";
  try {
    const result=await request(`/api/analysis/${analysisId}/candidates/${candidateId}/analogs`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({max_results:5,pool_limit:2000})});
    analogCache.set(key,result);
    while(analogCache.size>16) analogCache.delete(analogCache.keys().next().value);
    if(analogKey()===key) renderAnalogResults(result);
  } catch(error) {
    if(analogKey()===key) $("analog-summary").textContent=`历史检索未完成：${error.message}`;
    throw error;
  } finally {setBusy(false);}
}

function exportAnalogs() {
  const result=analogCache.get(analogKey());
  if(!result || state.busy) return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:"application/json"}));
  const link=document.createElement("a");
  link.href=url;link.download=`elliott-analogs-${result.analysis_id}-${result.candidate_id}.json`;
  document.body.appendChild(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function renderCandidates(candidates, preferredId = null) {
  const scope = $("candidate-scope").value || "current";
  const family = $("pattern-filter").value;
  const scale = $("scale-filter").value;
  const allCount = candidates.length;
  candidates = candidates.filter((candidate) => (scope === "all" || scope === "current" && candidate.is_current || candidate.state === scope) && (!family || candidate.pattern_type === family) && (!scale || candidate.scale === scale));
  const list = $("candidate-list");
  $("candidate-count").textContent = `${candidates.length}/${allCount}`;
  if (!candidates.length) {
    clearSelectionDisplay();
    list.className = "candidate-list empty-state";
    list.textContent = "此筛选下没有候选。可切换全部历史路径或手工绘制计数。";
    return;
  }
  list.className = "candidate-list";
  const preferred = candidates.find((item) => item.candidate_id === preferredId);
  const visible = candidates.slice(0, 20);
  if (preferred && !visible.includes(preferred)) visible[visible.length - 1] = preferred;
  list.innerHTML = visible.map((candidate) => {
    const selectedScore = candidate.selection && Object.hasOwn(candidate.selection,"selected_score") ? candidate.selection.selected_score : candidate.features?.score;
    const score = selectedScore == null ? "—" : Number(selectedScore).toFixed(1);
    const rule = candidate.count_evidence?.needs_recount ? "端点待复核" :
      ({developing:"进行中",complete:"端点完成",invalidated:"已失效"})[candidate.state] || candidate.state;
    return `<button type="button" class="candidate-row" data-id="${escapeHtml(candidate.candidate_id)}">
      <span class="candidate-main"><span class="candidate-name">${escapeHtml(candidate.rank)} · ${escapeHtml(candidate.pattern_name)}</span><span class="candidate-score">${score}</span></span>
      <span class="candidate-sub"><span>${candidate.direction === "up" ? "向上" : candidate.direction === "down" ? "向下" : "混合"} · ${candidate.anchor_constraint ? `锁定方案 v${escapeHtml(candidate.anchor_constraint.plan_version)}` : escapeHtml(candidate.scale || "未分配尺度")}</span><span class="candidate-status">${escapeHtml(rule)}</span></span>
    </button>`;
  }).join("");
  list.querySelectorAll(".candidate-row").forEach((row) => row.addEventListener("click", () => {
    if(state.busy) return;
    const candidate = candidates.find((item) => item.candidate_id === row.dataset.id);
    if (candidate) showCandidate(candidate);
  }));
  showCandidate(preferred || candidates.find((item) => item.candidate_id === state.selected?.candidate_id) || candidates.find((item)=>item.hypothesis_id && item.hypothesis_id===state.preferredHypothesisId) || candidates[0]);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}

function analysisOptions() {
  const windows = ($("pivot-windows").value || "2,5,13").split(",").map(Number);
  if (!windows.length || windows.length > 5 || windows.some((n) => !Number.isInteger(n) || n < 1 || n > 50)) throw new Error("转折窗口须为1至50的整数，最多5个");
  const thresholds=($("dc-thresholds").value || "0.5,1,2").split(",").map((value)=>Number(value)/100);
  if(!thresholds.length || thresholds.length>5 || thresholds.some((n)=>!Number.isFinite(n) || n<0.0001 || n>0.5)) throw new Error("方向变化阈值须为0.01%至50%，最多5个");
  return { pivot_method: $("pivot-method").value || "scipy", pivot_windows: windows, dc_thresholds:thresholds, ranking_mode:$("ranking-mode").value || "relative", include_in_progress: $("include-progress").checked !== false, leading_convention: $("leading-convention").value || "33333", time_model:$("time-model").value || "fibonacci", time_basis:$("time-basis").value || "calendar_days", price_scale: $("price-scale").value || "arithmetic" };
}

function setEditorFromCandidate(candidate) {
  state.drawMode = false; state.moveIndex = null;
  const editable = true;
  state.editing = editable ? candidate.pivots.map((point) => ({index:point.index, price:point.price, kind:point.kind})) : [];
  if (editable) $("manual-pattern").value = candidate.pattern_type;
  $("drawing-state").textContent = editable ? "修改表格，或点击某行的移点后在图表选位" : "此候选为复合浪；可查看分解，或另绘制手工计数";
  renderPointEditor();
}

function renderPointEditor() {
  const bars = state.analysis?.bars || [];
  const pattern=$("manual-pattern").value;
  const labels = pattern.startsWith("double_") ? ["0","W","X","Y"] : pattern.startsWith("triple_") ? ["0","W","X","Y","X2","Z"] : ["zigzag","flat"].includes(pattern) ? ["0","A","B","C"] : pattern.includes("triangle") ? ["0","A","B","C","D","E"] : ["0","1","2","3","4","5"];
  $("point-editor").innerHTML = state.editing.map((point,i) => `<tr><td>${labels[i] || i}</td><td><input type="number" data-point="${i}" data-field="index" value="${point.index}" min="0" max="${bars.length-1}" aria-label="浪点${i} K线索引" /></td><td>${escapeHtml(bars[point.index]?.timestamp || "超出范围")}</td><td><input type="number" step="any" data-point="${i}" data-field="price" value="${point.price}" aria-label="浪点${i} 价格" /></td><td><button type="button" class="button small" data-move="${i}">移点</button> <button type="button" class="button small" data-remove="${i}">删除</button></td></tr>`).join("") || '<tr><td colspan="5">尚无浪点</td></tr>';
  $("point-editor").querySelectorAll("input[data-point]").forEach((node) => node.addEventListener("change", () => {
    if(state.busy) return;
    const point = state.editing[Number(node.dataset.point)];
    point[node.dataset.field] = Number(node.value);
    if (node.dataset.field === "index" && bars[point.index]) point.price = point.kind === "high" ? (bars[point.index].analysis_high ?? bars[point.index].high) : (bars[point.index].analysis_low ?? bars[point.index].low);
    renderPointEditor();
  }));
  $("point-editor").querySelectorAll("[data-move]").forEach((node) => node.addEventListener("click", () => {if(state.busy)return;state.drawMode=false; state.moveIndex=Number(node.dataset.move); $("drawing-state").textContent=`正在移动浪点${state.moveIndex}，请点击图表`; }));
  $("point-editor").querySelectorAll("[data-remove]").forEach((node) => node.addEventListener("click", () => {if(state.busy)return;state.editing.splice(Number(node.dataset.remove),1);renderPointEditor();}));
  refreshControlState();
}

function startDrawing() {
  if(state.busy) return;
  if (!state.analysis) { status("请先载入行情并运行分析，再在该快照上绘制。", "error"); return; }
  state.editing=[]; state.drawMode=true; state.moveIndex=null; renderPointEditor();
  $("drawing-state").textContent="在图表按时间顺序点击浪点，自动吸附高/低价；完成后校验并保存";
}

function onChartClick(param) {
  if(state.busy) return;
  if ((!state.drawMode && state.moveIndex == null) || !param.point || param.time == null || !state.analysis) return;
  const bars=state.analysis.bars;
  const index=bars.findIndex((bar)=>timestampToChartTime(bar.timestamp)===param.time);
  if(index<0) {status("请选择已观察K线，不要在未来空白区选点。","error");return;}
  const bar=bars[index], raw=state.candleSeries.coordinateToPrice(param.point.y);
  if(raw==null) return;
  const high=bar.analysis_high ?? bar.high, low=bar.analysis_low ?? bar.low;
  const kind=Math.abs(raw-high)<=Math.abs(raw-low)?"high":"low";
  const point={index,price:kind==="high"?high:low,kind};
  if(state.moveIndex!=null) {state.editing[state.moveIndex]=point;state.moveIndex=null;}
  else {
    const pattern=$("manual-pattern").value;
    const maximum=["zigzag","flat"].includes(pattern) || pattern.startsWith("double_")?4:6;
    if(state.editing.length>=maximum) {status("浪点数量已足够，请校验或删除后重选。","error");return;}
    state.editing.push(point);
  }
  renderPointEditor();
  $("drawing-state").textContent=`已选择${state.editing.length}个浪点，可继续选点或校验`;
}

async function previewManual(save=false) {
  if(state.busy) return;
  if(!state.analysis) throw new Error("请先运行分析");
  const analysisId=state.analysis.analysis_id;
  const body={pattern_type:$("manual-pattern").value,points:state.editing,note:$("annotation-note").value};
  const suffix=save?"manual-counts":"preview";
  setBusy(true);
  try {
  const result=await request(`/api/analysis/${analysisId}/${suffix}`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  if(state.analysis?.analysis_id!==analysisId) throw new Error(save?"计数已保存到原快照；当前视图已变化，请从原快照查看":"当前快照已变化，旧预览结果已忽略");
  const candidate=save?result.corrected_payload:result;
  showCandidate(candidate,true);
  state.drawMode=false;state.moveIndex=null;
  status(save?"人工计数已保存，原始快照保持不变。":candidate.rule.status==="rejected"?"该计数存在硬规则违规，请查看规则表并修改。":"端点校验通过，可保存人工计数。",candidate.rule.status==="rejected"?"error":"success");
  if(save) {
    state.livePlan = result.adopted_plan || null;
    renderPlanStatus();
    await refreshSavedCounts();
  }
  return result;
  } finally {setBusy(false);}
}

async function refreshSavedCounts() {
  if(!state.analysis) return;
  const analysisId=state.analysis.analysis_id;
  const result=await request(`/api/analysis/${analysisId}/annotations`);
  if(state.analysis?.analysis_id!==analysisId) return;
  state.savedCounts=result.annotations.filter((row)=>row.corrected_payload?.pattern_type && row.corrected_payload?.pivots);
  $("saved-counts").innerHTML='<option value="">已保存人工计数</option>'+state.savedCounts.map((item,index)=>`<option value="${index}">${escapeHtml(item.corrected_payload.pattern_name)} · ${escapeHtml(item.created_at)}</option>`).join("");
  $("saved-counts").value="";
  refreshControlState();
}

function loadSavedCount() {
  if(state.busy || !state.analysis || $("saved-counts").value==="") return;
  const item=state.savedCounts[Number($("saved-counts").value)];
  if(!item || item.analysis_id && item.analysis_id!==state.analysis.analysis_id) throw new Error("此人工计数不属于当前快照，请重新载入标注列表");
  showCandidate(item.corrected_payload);
}

function renderPlanStatus() {
  const historical = state.analysis?.quality_summary?.adopted_plan_state;
  const live = state.livePlan;
  const matches = live && state.analysis && ["symbol", "interval", "source"].every((key) => live[key] === state.analysis[key]);
  const text = [];
  if (matches) {
    text.push(`本机采用方案 v${live.plan_version} · ${live.status === "invalidated" ? "边界已触发" : "已持久锁定"}`);
  }
  if (historical) {
    text.push(`当前快照 v${historical.plan_version} · ${historical.reason || ""} · ${historical.branch_count || 0} 条锁定计数`);
  }
  $("adopted-plan-status").textContent = text.join("  /  ");
  $("unlock-count").disabled = !!state.busy || !matches;
}

async function refreshLivePlan(snapshot) {
  if (!snapshot?.source) return;
  const query = new URLSearchParams({symbol: snapshot.symbol, interval: snapshot.interval, source: snapshot.source});
  const result = await request(`/api/plans/active?${query}`);
  if (state.analysis === snapshot) {
    state.livePlan = result.plan;
    renderPlanStatus();
  }
}

async function unlockLivePlan() {
  if (state.busy || !state.livePlan || $("unlock-count").disabled) return;
  const id = state.livePlan.plan_id;
  setBusy(true);
  try {
    await request(`/api/plans/${encodeURIComponent(id)}/unlock`, {method: "POST"});
    state.livePlan = null;
    renderPlanStatus();
    status("已解除本机锁定。新的分析会使用普通候选，已有快照仍可回看。", "success");
  } finally {
    setBusy(false);
    renderPlanStatus();
  }
}

function setupReplay(snapshot) {
  state.replayBase=snapshot.analysis_id;state.replayBars=snapshot.bars;
  $("replay-slider").max=Math.max(11,snapshot.bars.length-1);
  $("replay-slider").value=Math.max(11,snapshot.bars.length-1);
  $("replay-slider").disabled=snapshot.bars.length<12;
  updateReplayLabel();
}

function updateReplayLabel() {
  const bar=state.replayBars[Number($("replay-slider").value)];
  $("replay-label").textContent=bar?`截至 ${bar.end_time || bar.timestamp}`:"分析后可逐根回放";
}

async function applySnapshot(result, resetReplay=true) {
  state.savedCounts=[];$("saved-counts").innerHTML='<option value="">已保存人工计数</option>';$("saved-counts").value="";
  state.analysis=result;state.bars=result.bars;state.selected=null;
  state.source=result.source || null;
  const provider=state.providers.find((item)=>item.id===result.source?.split(":")[0]);
  if(provider) {$("provider").value=provider.id;renderProviderControls(provider);}
  $("symbol").innerHTML=`<option value="${escapeHtml(result.symbol)}">${escapeHtml(result.symbol)}</option>`;
  $("symbol").value=result.symbol;
  $("interval").value=result.interval;
  $("chart-title").textContent=`${result.symbol} · ${result.interval} · ${result.bars.length} 根快照 K 线`;
  const config=result.quality_summary?.analysis_config || {};
  $("history-start").value=config.history_start?config.history_start.slice(0,10):"";
  state.historyOriginChosen = true;
  $("time-model").value=config.time_model || "fibonacci";
  $("time-basis").value=config.time_basis || "calendar_days";
  $("price-scale").value=config.price_scale || "arithmetic";
  $("ranking-mode").value=config.ranking_mode || "relative";
  $("dc-thresholds").value=(config.dc_thresholds || [0.005,0.01,0.02]).map((value)=>Number((value*100).toFixed(6))).join(",");
  if(config.pivot_method) $("pivot-method").value=config.pivot_method;
  if(config.pivot_windows) $("pivot-windows").value=config.pivot_windows.join(",");
  if(config.include_in_progress!=null) $("include-progress").checked=config.include_in_progress;
  $("leading-convention").value=result.quality_summary?.analysis_config?.leading_convention || "33333";
  drawBars(result.bars);
  state.chart?.priceScale?.("right")?.applyOptions({
    mode: config.effective_price_scale === "log" ? (chartExports?.PriceScaleMode?.Logarithmic ?? 1) : 0,
  });
  $("scale-filter").innerHTML='<option value="">所有尺度</option>'+Object.keys(result.pivot_scales || {}).map((scale)=>`<option value="${scale}">${scale}</option>`).join("") +
    (result.candidates.some((item) => item.anchor_constraint) ? '<option value="constrained">锁定方案</option>' : "");
  $("chart-summary").textContent=`${result.pivots.length}个基础转折 · ${result.candidates.length}个候选 · 截至 ${result.as_of}`;
  if(resetReplay) setupReplay(result);
  if(result.candidates.length && result.candidates.every((item)=>item.is_current==null)) $("candidate-scope").value="all";
  renderCandidates(result.candidates);
  updateTimeframeControls();
  await refreshSavedCounts();
  renderPlanStatus();
}

function updateTimeframeControls() {
  const current=state.analysis?.interval || $("interval").value;
  const previous=$("linked-interval").value;
  const alternatives=["1d","4h","1h"].filter((interval)=>interval!==current);
  $("linked-interval").innerHTML=alternatives.map((interval)=>`<option value="${interval}">${({"1d":"日线","4h":"4小时","1h":"1小时"})[interval]}</option>`).join("");
  $("linked-interval").value=alternatives.includes(previous)?previous:alternatives[0];
  $("linked-back").disabled=!!state.busy || !state.timeframeStack.length;
  renderTimeframeEvidence();
}

function renderTimeframeEvidence() {
  const report=state.timeframeEvidence;
  const active=report && [report.coarse_analysis_id,report.fine_analysis_id].includes(state.analysis?.analysis_id);
  if(!active) {
    $("timeframe-summary").textContent=report?"回放已改变观察时点；此时不显示原对照证据。可返回原周期，或按当前时点重新建立对照。":"分析后可从同一来源缓存建立跨周期对照；缺少目标周期行情时请先拉取，首次建立后冻结保存。";
    $("timeframe-evidence").textContent="";
    return;
  }
  $("timeframe-summary").textContent=`共同截止 ${report.as_of} · `+report.windows.map((item)=>`${item.interval} ${item.bars}根（${item.start} 至 ${item.end}）`).join("；")+(report.shared_window?"":"；两组行情没有重叠区间");
  const candidate=state.selected;
  const edges=(report.edges || []).filter((edge)=>state.analysis.analysis_id===report.coarse_analysis_id?edge.parent_id===candidate?.candidate_id:edge.child_id===candidate?.candidate_id);
  $("timeframe-evidence").textContent=candidate?`当前候选有 ${edges.length} 条跨周期端点关系；${edges.length?"仅表示相容家族的价位与K线区间对应，深层结构仍待核验。":"尚无可证明的跨周期分解，不作主/子浪推断。"}`:"选择候选查看跨周期端点证据。";
}

async function openLinkedTimeframe() {
  if(state.busy) return;
  if(!state.analysis) throw new Error("请先运行分析或载入快照");
  const base=state.analysis;
  setBusy(true);
  try {
    const result=await request(`/api/analysis/${base.analysis_id}/timeframes`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({interval:$("linked-interval").value,limit:Number($("linked-lookback").value || 5000)})});
    const selectedId=state.selected?.candidate_id;
    const links=result.comparison.edges.filter((edge)=>base.analysis_id===result.comparison.coarse_analysis_id?edge.parent_id===selectedId:edge.child_id===selectedId);
    const targetIds=links.map((edge)=>base.analysis_id===result.comparison.coarse_analysis_id?edge.child_id:edge.parent_id);
    const mapped=result.snapshot.candidates.find((item)=>targetIds.includes(item.candidate_id));
    state.timeframeStack.push({snapshot:base,hypothesis:state.preferredHypothesisId,evidence:result.comparison,filters:[$("candidate-scope").value,$("pattern-filter").value,$("scale-filter").value]});
    state.timeframeEvidence=result.comparison;state.preferredHypothesisId=mapped?.hypothesis_id || null;
    $("candidate-scope").value=mapped?"all":"current";$("pattern-filter").value="";$("scale-filter").value="";
    await applySnapshot(result.snapshot);
    await refreshHistory();
    status(`${result.reused_frozen_link?"已载入冻结对照":"已建立并冻结跨周期对照"}，截止时点和数据来源保持一致。`,"success");
  } finally {setBusy(false);}
}

async function backLinkedTimeframe() {
  if(state.busy || !state.timeframeStack.length) return;
  setBusy(true);
  try {
    const previous=state.timeframeStack.pop();
    state.timeframeEvidence=previous.evidence;state.preferredHypothesisId=previous.hypothesis;
    await applySnapshot(previous.snapshot);
    if(previous.filters) {
      ["candidate-scope","pattern-filter","scale-filter"].forEach((id,index)=>{$(id).value=previous.filters[index];});
      renderCandidates(previous.snapshot.candidates);
    }
    status("已返回原周期的冻结快照。","success");
  } finally {setBusy(false);}
}

async function runReplay() {
  if(state.busy) return;
  setBusy(true);
  try {
  if(!state.replayBase) throw new Error("请先运行分析或载入快照");
  const previousId=state.analysis?.analysis_id;
  const bar=state.replayBars[Number($("replay-slider").value)];
  if(!bar) throw new Error("请选择有效回放K线");
  const asOf=bar.end_time || new Date(Date.parse(bar.timestamp)+({"1d":86400,"4h":14400,"1h":3600})[bar.interval || $("interval").value]*1000).toISOString();
  const result=await request(`/api/analysis/${state.replayBase}/replay`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({as_of:asOf,...analysisOptions()})});
  await applySnapshot(result,false);
  $("replay-changes").textContent="";
  if(previousId) {
    try {
      const changes=await request(`/api/analysis/${result.analysis_id}/changes?previous_id=${encodeURIComponent(previousId)}`);
      $("replay-changes").textContent=`与上一观察时点相比：${changes.observed_changes.join("；")}（差异记录，不代表唯一改判原因）`;
      const detail=changes.ranking_evidence;
      if(detail) {
        const describe=(item)=>item?`${item.pattern || "候选"}/${item.scale || "尺度未分配"}，相对分${item.score==null?"—":Number(item.score).toFixed(1)}，历史腿支持${item.supported_legs ?? "—"}/${item.observed_legs ?? "—"}`:"未保留或不存在";
        $("replay-changes").textContent+=`；新首选：${describe(detail.current_top)}；原路径当前：${describe(detail.previous_path_now)}`;
      }
    } catch(error) {$("replay-changes").textContent=`差异记录暂不可用：${error.message}`;}
  }
  await refreshHistory();
  status("已使用冻结行情按此时点重算，右侧未来K线未进入分析。","success");
  } finally {setBusy(false);}
}

async function loadBars() {
  const interval = $("interval").value;
  const params = new URLSearchParams({ symbol: selectedSymbol(), interval, limit: "5000" });
  if (!state.source) {
    const provider = $("provider").value;
    const matches = state.catalog.filter((item) => item.symbol === selectedSymbol()
      && item.interval === interval && item.source.split(":")[0] === provider);
    if (!matches.length) throw new Error("所选行情源和周期还没有缓存，请先拉取或导入行情。");
    if (matches.length > 1) throw new Error("所选标的有多份缓存，请在本机已存行情中选择一份并载入。");
    state.source = matches[0].source;
  }
  params.set("source", state.source);
  const result = await request(`/api/bars?${params}`);
  state.bars = result.bars;
  if (!state.bars.length) throw new Error("所选来源和周期还没有已存行情");
  drawBars(state.bars);
  $("quality-pill").textContent = `${result.count} 根 K 线`;
  $("quality-pill").className = "pill good";
  $("chart-title").textContent = `${selectedSymbol()} · ${interval} · ${result.count} 根 K 线`;
}

async function analyze() {
  if(state.busy) return;
  setBusy(true);
  try {
  if (!state.bars.length) await loadBars();
  if ($("interval").value === "1d" && !state.historyOriginChosen && !$("history-start").value) {
    const series = state.catalog.find((item) => item.symbol === selectedSymbol()
      && item.interval === "1d" && item.source === state.source);
    if (series?.count >= 20000) throw new Error("日线缓存达到 20,000 根，请选择较近的固定历史起点后再分析。");
    if (series?.start) $("history-start").value = series.start.slice(0, 10);
  }
  const result = await request("/api/analysis", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ symbol: selectedSymbol(), interval: $("interval").value, source: state.source, limit: Number($("lookback").value || 600), history_start:$("history-start").value?`${$("history-start").value}T00:00:00Z`:null, ...analysisOptions() }),
  });
  state.timeframeStack=[];state.timeframeEvidence=null;
  await applySnapshot(result);
  try {
    await refreshLivePlan(result);
  } catch (error) {
    $("adopted-plan-status").textContent = "暂时无法读取本机锁定状态 " + error.message;
  }
  await refreshHistory();
  status("数浪完成。可切换候选、查看投射、编辑浪点或逐根回放。", "success");
  } finally {setBusy(false);}
}

async function fetchOrImport() {
  if(state.busy) return;
  const provider = $("provider").value;
  const interval = $("interval").value;
  const button = $("fetch-button");
  button.disabled = true;
  setBusy(true);
  status("正在载入行情，请稍候…");
  try {
    if (provider === "demo") {
      const result = await request("/api/demo/seed", { method: "POST" });
      state.source = result.source;
      $("interval").value = result.interval;
      status(`已载入 ${result.stored} 根合成演示 K 线。`, "success");
    } else if (provider === "csv") {
      const file = $("csv-file").files[0];
      if (!file) throw new Error("请先选择 CSV 或 Parquet 文件");
      const form = new FormData();
      form.append("file", file);
      form.append("symbol", selectedSymbol());
      form.append("interval", interval);
      const result = await request("/api/data/import", { method: "POST", body: form });
      state.source = result.source;
      status(`导入 ${result.stored} 根 K 线；${qualityText(result.quality.flags)}`, "success");
    } else {
      const start = new Date(`${$("start-date").value}T00:00:00Z`);
      const end = new Date(`${$("end-date").value}T00:00:00Z`);
      end.setUTCDate(end.getUTCDate() + 1);
      const result = await request("/api/data/fetch", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, symbol: selectedSymbol(), interval, start: start.toISOString(), end: end.toISOString() }),
      });
      state.source = result.source;
      status(`拉取 ${result.stored} 根已完成 K 线；${qualityText(result.quality.flags)}`, "success");
    }
    await loadBars();
    resetCandidateDisplay();
    await refreshCatalog();
  } catch (error) {
    status(error.message, "error");
  } finally {
    setBusy(false);
  }
}

async function annotate(verdict) {
  if(state.busy) return;
  if (!state.analysis || !state.selected) {
    status("先运行分析并选择一个候选浪型。", "error");
    return;
  }
  if (verdict === "corrected") {
    try {await previewManual(true);} catch(error) {status(error.message,"error");}
    return;
  }
  if(state.selected.scale==="manual") {status("手工计数请使用“保存人工计数”按钮","error");return;}
  const analysisId=state.analysis.analysis_id, candidateId=state.selected.candidate_id, note=$("annotation-note").value;
  setBusy(true);
  try {
    await request(`/api/analysis/${analysisId}/annotations`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ candidate_id: candidateId, verdict, note, corrected_payload: {} }),
    });
    status(`已保存“${verdict}”标注。`, "success");
  } catch (error) { status(error.message, "error"); }
  finally {setBusy(false);}
}

async function refreshHistory() {
  const result = await request("/api/history?limit=40");
  const select = $("history-select");
  const current = state.analysis?.analysis_id;
  select.innerHTML = '<option value="">历史快照</option>' + result.history.map((item) =>
    `<option value="${escapeHtml(item.analysis_id)}" ${item.analysis_id === current ? "selected" : ""}>${escapeHtml(item.interval)} · ${escapeHtml(item.as_of)} · ${escapeHtml(item.analysis_id.slice(0, 8))}</option>`
  ).join("");
}

async function loadHistory() {
  if(state.busy) return;
  const id = $("history-select").value;
  if (!id) return;
  setBusy(true);
  try {
    const result = await request(`/api/analysis/${id}`);
    if (!result.bars?.length) throw new Error("此旧版快照未保存原始 K 线，无法完整回放");
    resetCandidateDisplay();
    await applySnapshot(result);
    status(`已载入快照 ${id}。`, "success");
  } catch (error) { status(error.message, "error"); }
  finally {setBusy(false);}
}

let chartExports;
function clearSelectionDisplay() {
  state.selected=null;state.editing=[];state.drawMode=false;state.moveIndex=null;
  clearOverlays();renderPointEditor();
  for(const id of ["rule-table","ratio-evidence","target-summary","count-evidence","subdivision-summary","subdivision-table","run-meta","time-model-summary","time-reference-table","selection-summary","spacetime-evidence","analog-results"]) $(id).innerHTML="";
  $("analog-summary").textContent="选择候选后，可查找其开始之前已确认的历史相似结构。";
  $("explanation").innerHTML='<p class="empty-state">选择候选后查看价格、时间与规则。</p>';
  $("corrected-payload").value="";$("annotation-note").value="";
  $("drawing-state").textContent="选择候选或绘制新计数";
  renderTimeframeEvidence();refreshControlState();
}

function resetCandidateDisplay(message="行情已载入，点击分析候选浪。") {
  state.analysis = null;
  state.savedCounts=[];state.replayBase=null;state.replayBars=[];state.preferredHypothesisId=null;
  state.timeframeStack=[];state.timeframeEvidence=null;updateTimeframeControls();
  clearSelectionDisplay();
  $("saved-counts").innerHTML='<option value="">已保存人工计数</option>';$("saved-counts").value="";
  $("replay-slider").min="11";$("replay-slider").max="11";$("replay-slider").value="11";
  $("replay-label").textContent="分析后可逐根回放";
  $("replay-changes").textContent="";
  $("chart-summary").textContent="尚未分析";
  $("candidate-scope").value="current";$("pattern-filter").value="";
  $("scale-filter").innerHTML='<option value="">所有尺度</option>';$("scale-filter").value="";
  $("candidate-list").className="candidate-list empty-state";
  $("candidate-list").textContent = message;
  $("candidate-count").textContent = "0";
  refreshControlState();
}
async function init() {
  $("end-date").value = new Date().toISOString().slice(0, 10);
  $("fetch-button").addEventListener("click", fetchOrImport);
  $("analyze-button").addEventListener("click", () => analyze().catch((error) => status(error.message, "error")));
  $("history-button").addEventListener("click", loadHistory);
  $("load-cache").addEventListener("click", () => loadCachedSeries().catch((error) => status(error.message, "error")));
  $("history-start").addEventListener("input", () => { state.historyOriginChosen = true; });
  $("provider").addEventListener("change", updateProviderControls);
  $("pivot-method").addEventListener("change", refreshControlState);
  $("symbol").addEventListener("change", resetAnalysis);
  $("interval").addEventListener("change", ()=>{resetAnalysis();constrainYahooHistory();});
  const safe = (fn) => () => Promise.resolve().then(fn).catch((error)=>status(error.message,"error"));
  $("load-analogs").addEventListener("click",safe(loadAnalogs));
  $("export-analogs").addEventListener("click",exportAnalogs);
  $("draw-count").addEventListener("click",startDrawing);
  $("cancel-draw").addEventListener("click",()=>{state.drawMode=false;state.moveIndex=null;$("drawing-state").textContent="已结束选点";});
  $("manual-pattern").addEventListener("change",renderPointEditor);
  $("preview-count").addEventListener("click",safe(()=>previewManual(false)));
  $("save-count").addEventListener("click",safe(()=>previewManual(true)));
  $("unlock-count").addEventListener("click", () => unlockLivePlan().catch((error) => status(error.message, "error")));
  $("load-saved-count").addEventListener("click",safe(loadSavedCount));
  for(const id of ["show-projections","show-channels","show-children"]) $(id).addEventListener("change",()=>{if(state.selected)showCandidate(state.selected,true);});
  for(const id of ["candidate-scope","pattern-filter","scale-filter"]) $(id).addEventListener("change",()=>{if(state.analysis)renderCandidates(state.analysis.candidates);});
  $("replay-slider").addEventListener("input",updateReplayLabel);
  $("replay-run").addEventListener("click",safe(runReplay));
  $("linked-open").addEventListener("click",safe(openLinkedTimeframe));
  $("linked-back").addEventListener("click",safe(backLinkedTimeframe));
  for(const [id,step] of [["replay-back",-1],["replay-next",1]]) $(id).addEventListener("click",safe(async()=>{const slider=$("replay-slider");slider.value=Math.min(Number(slider.max),Math.max(11,Number(slider.value)+step));updateReplayLabel();await runReplay();}));
  document.querySelectorAll("[data-verdict]").forEach((button) => button.addEventListener("click", () => annotate(button.dataset.verdict)));
  try {
    await loadProviders();
    await refreshCatalog();
    await refreshHistory();
    const patternData=await request("/api/patterns");
    $("pattern-filter").innerHTML='<option value="">所有浪型</option>'+patternData.patterns.map((item)=>`<option value="${item.id}">${escapeHtml(item.label)}</option>`).join("");
    $("connection-state").textContent = "本地服务已连接";
  } catch (error) { status(`读取数据源失败：${error.message}`, "error"); }
  try {
    chartExports = await import(chartModuleUrl);
    const { createChart, CandlestickSeries, LineSeries, createSeriesMarkers } = chartExports;
    const host = $("chart");
    state.chart = createChart(host, {
      width: host.clientWidth,
      height: host.clientHeight,
      layout: { background: { color: "#0b151d" }, textColor: "#aab7c2", fontFamily: "DM Sans, sans-serif" },
      grid: { vertLines: { color: "#182833" }, horzLines: { color: "#182833" } },
      rightPriceScale: { borderColor: "#344958" },
      timeScale: { borderColor: "#344958", timeVisible: true, secondsVisible: false, rightOffset: 20 },
      crosshair: { mode: 0 },
    });
    state.chartExports = { LineSeries };
    state.candleSeries = state.chart.addSeries(CandlestickSeries, {
      upColor: "#55c8b4", downColor: "#e77d78", borderVisible: false,
      wickUpColor: "#55c8b4", wickDownColor: "#e77d78",
    });
    state.markerApi = createSeriesMarkers(state.candleSeries, []);
    state.chart.subscribeClick(onChartClick);
    new ResizeObserver(() => state.chart.applyOptions({ width: host.clientWidth, height: host.clientHeight })).observe(host);
    window.chartExports = { LineSeries };
    $("connection-state").textContent = "本地服务已连接";
    const cached=state.catalog.findIndex((item)=>item.source.startsWith($("provider").value+":"));
    if(cached>=0) {$("cached-series").value=String(cached);await loadCachedSeries();}
  } catch (error) {
    $("connection-state").textContent = "图表资源载入失败";
    status(`无法载入交互图表模块：${error.message}`, "error");
    // Data controls remain usable even when the chart module cannot initialize.
  }
}

init();
