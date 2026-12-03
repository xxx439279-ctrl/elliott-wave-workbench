const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Exercise user flows with deterministic HTTP and chart boundaries. The chart
// vendor module and the browser renderer are outside this smoke check's scope.
const code = fs.readFileSync(path.join(__dirname, "../src/elliott_wave/static/app.js"), "utf8").replace(/\ninit\(\);\s*$/, "\n");
const nodes = new Map();
const requests = [];
const requestOptions = [];
let resolver;
let displayedCandles;
const context = vm.createContext({
  URLSearchParams, Date, console,
  document: {
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, { value: "", textContent: "", className: "", innerHTML: "", files: [], disabled: false, querySelectorAll() { return []; }, addEventListener() {} });
      return nodes.get(id);
    },
    querySelectorAll() { return []; },
  },
  fetch: async (url, options) => {
    requests.push(url);
    requestOptions.push({url,options});
    const payload = resolver(url);
    return { ok: true, json: async () => payload };
  },
  saveDisplayed(data) { displayedCandles = data; },
});
vm.runInContext(code, context);
vm.runInContext('state.chart = { timeScale: () => ({ fitContent() {} }), removeSeries() {} }; state.candleSeries = { setData: saveDisplayed, coordinateToPrice: () => 11.9 };', context);
const node = (id) => context.document.getElementById(id);
const frozenBar = { timestamp: "2024-01-02T00:00:00Z", open: 10, high: 12, low: 9, close: 11 };

(async () => {
  node("provider").value = "demo";
  node("interval").value = "4h";
  resolver = (url) => {
    if (url === "/api/demo/seed") return { stored: 1, source: "demo:synthetic", interval: "1d" };
    if (url.startsWith("/api/bars?")) return { count: 1, bars: [frozenBar] };
    if (url === "/api/data/catalog") return { series: [] };
    throw new Error(`Unexpected request: ${url}`);
  };
  await vm.runInContext("fetchOrImport()", context);
  assert.equal(node("interval").value, "1d");
  assert.equal(displayedCandles[0].close, 11);
  assert.match(requests.find((url)=>url.startsWith("/api/bars?")), /interval=1d/);
  assert.equal(node("status-message").className, "status-message success");

  requests.length = 0;
  node("history-select").value = "snapshot-1";
  resolver = (url) => {
    if (url.endsWith("/annotations")) return { annotations: [] };
    assert.equal(url, "/api/analysis/snapshot-1");
    return { analysis_id: "snapshot-1", symbol: "GC.CSV", source: "csv:old.csv", interval: "1d", bars: [frozenBar], pivots: [], candidates: [], quality_summary: {} };
  };
  await vm.runInContext("loadHistory()", context);
  assert.deepEqual(requests, ["/api/analysis/snapshot-1", "/api/analysis/snapshot-1/annotations"]);
  assert.equal(displayedCandles[0].close, 11);
  assert.match(node("status-message").textContent, /已载入快照/);
  vm.runInContext('state.providers = [{ id: "sina", intervals:["1d"], instruments:[{symbol:"GC.SINA",label:"COMEX"}],description:"daily", enabled:true }, { id:"databento",intervals:["1d","4h"],instruments:[{symbol:"GC.v.0",label:"GC"}],description:"key missing",enabled:false }]',context);
  node("provider").value="sina";
  vm.runInContext("updateProviderControls()",context);
  assert.match(node("symbol").innerHTML,/GC.SINA/);
  assert.doesNotMatch(node("interval").innerHTML,/4h/);
  assert.equal(node("fetch-button").disabled,false);
  node("provider").value="databento";
  vm.runInContext("updateProviderControls()",context);
  assert.equal(node("fetch-button").disabled,true);

  vm.runInContext('state.analysis={analysis_id:"snapshot-1",bars:[{timestamp:"2024-01-02T00:00:00Z",high:12,low:9}]};state.drawMode=true;state.editing=[];',context);
  vm.runInContext('onChartClick({time:1704153600,point:{y:1}})',context);
  assert.equal(vm.runInContext("state.editing[0].index",context),0);
  assert.equal(vm.runInContext("state.editing[0].price",context),12);
  assert.equal(vm.runInContext("state.editing[0].kind",context),"high");
  vm.runInContext('state.replayBase="snapshot-1";state.replayBars=Array.from({length:12},(_,i)=>({timestamp:new Date(Date.UTC(2024,0,2+i)).toISOString(),end_time:new Date(Date.UTC(2024,0,3+i)).toISOString(),open:10,high:12,low:9,close:11,interval:"1d"}));',context);
  node("replay-slider").value="11";
  node("leading-convention").value="53535";
  node("time-model").value="hybrid";
  node("time-basis").value="bars";
  resolver=(url)=>{
    if(url.endsWith("/replay")) return {analysis_id:"replay-1",symbol:"GC.CSV",interval:"1d",bars:[frozenBar],pivots:[],candidates:[],quality_summary:{analysis_config:{leading_convention:"53535",time_model:"hybrid",time_basis:"bars"}}};
    if(url.endsWith("/annotations")) return {annotations:[]};
    if(url.startsWith("/api/history")) return {history:[]};
    throw new Error(`Unexpected request: ${url}`);
  };
  await vm.runInContext("runReplay()",context);
  const replayRequest=requestOptions.find((item)=>item.url.endsWith("/replay"));
  assert.equal(JSON.parse(replayRequest.options.body).leading_convention,"53535");
  assert.equal(JSON.parse(replayRequest.options.body).as_of,"2024-01-14T00:00:00.000Z");
  assert.equal(node("leading-convention").value,"53535");
  assert.equal(JSON.parse(replayRequest.options.body).time_model,"hybrid");
  assert.equal(JSON.parse(replayRequest.options.body).time_basis,"bars");
  assert.equal(node("time-model").value,"hybrid");
  assert.equal(node("time-basis").value,"bars");
  assert.match(node("status-message").textContent,/按此时点重算/);
  vm.runInContext('state.chart=null;state.selected=null;state.preferredHypothesisId="tracked-path";',context);
  const tracked = {candidate_id:"completed-follow-up",hypothesis_id:"tracked-path",is_current:true,pattern_type:"impulse",state:"complete",features:{score:70},rule:{status:"provisional",checks:[]},pivots:[0,1,2,3].map((i)=>({index:i,timestamp:new Date(Date.UTC(2024,0,2+i)).toISOString(),price:10+i,kind:i%2?"high":"low"}))};
  const higher = {...tracked,candidate_id:"higher-new-path",hypothesis_id:"different-path",features:{score:90}};
  context.selectionCandidates=[higher,tracked];
  node("candidate-scope").value="current";
  vm.runInContext("renderCandidates(selectionCandidates)",context);
  assert.equal(vm.runInContext("state.selected.candidate_id",context),"completed-follow-up");
  requests.length=0;
  const daily={analysis_id:"daily-root",symbol:"GC=F",source:"yahoo:GC=F",interval:"1d",as_of:"2024-01-20T00:00:00Z",bars:[frozenBar],pivots:[],candidates:[tracked],quality_summary:{analysis_config:{pivot_method:"fractal",pivot_windows:[1,3],leading_convention:"53535"}}};
  const child={...tracked,candidate_id:"four-hour-child",hypothesis_id:"child-hypothesis",is_current:false};
  const small={...daily,analysis_id:"four-hour-linked",interval:"4h",candidates:[child]};
  const report={as_of:daily.as_of,coarse_analysis_id:daily.analysis_id,fine_analysis_id:small.analysis_id,windows:[{interval:"1d",bars:1,start:frozenBar.timestamp,end:daily.as_of},{interval:"4h",bars:1,start:frozenBar.timestamp,end:daily.as_of}],shared_window:{start:frozenBar.timestamp,end:daily.as_of},edges:[{parent_id:tracked.candidate_id,child_id:child.candidate_id}]};
  context.rootSnapshot=daily;context.linkedResult={snapshot:small,comparison:report,reused_frozen_link:false};
  vm.runInContext('state.analysis=rootSnapshot;state.selected=rootSnapshot.candidates[0];state.preferredHypothesisId=state.selected.hypothesis_id;',context);
  node("candidate-scope").value="current";node("pattern-filter").value="impulse";node("scale-filter").value="";
  node("linked-interval").value="4h";node("linked-lookback").value="5000";
  resolver=(url)=>{
    if(url.endsWith("/timeframes")) return context.linkedResult;
    if(url.endsWith("/annotations")) return {annotations:[]};
    if(url.startsWith("/api/history")) return {history:[]};
    throw new Error(`Unexpected request: ${url}`);
  };
  await vm.runInContext("openLinkedTimeframe()",context);
  assert.equal(vm.runInContext("state.analysis.analysis_id",context),"four-hour-linked");
  assert.equal(vm.runInContext("state.selected.candidate_id",context),"four-hour-child");
  assert.equal(node("interval").value,"4h");
  assert.equal(node("linked-back").disabled,false);
  assert.equal(node("candidate-scope").value,"all");
  assert.match(node("timeframe-evidence").textContent,/1 条跨周期/);
  const linkedRequest=requestOptions.find((item)=>item.url.endsWith("/timeframes"));
  assert.deepEqual(JSON.parse(linkedRequest.options.body),{interval:"4h",limit:5000});
  // A replayed cutoff cannot continue displaying evidence from the old pair.
  vm.runInContext('state.analysis={...state.analysis,analysis_id:"replayed-cutoff"};renderTimeframeEvidence();',context);
  assert.match(node("timeframe-summary").textContent,/回放已改变观察时点/);
  assert.equal(node("timeframe-evidence").textContent,"");
  await vm.runInContext("backLinkedTimeframe()",context);
  assert.equal(vm.runInContext("state.analysis.analysis_id",context),"daily-root");
  assert.equal(vm.runInContext("state.selected.candidate_id",context),tracked.candidate_id);
  assert.equal(node("candidate-scope").value,"current");
  assert.equal(node("pattern-filter").value,"impulse");
  assert.equal(node("interval").value,"1d");
  assert.equal(node("linked-back").disabled,true);
  assert.match(node("timeframe-evidence").textContent,/1 条跨周期/);
  assert.ok(!requests.some((url)=>url.startsWith("/api/bars")));
  context.pendingCandidate={...tracked,features:{...tracked.features,profile:"impulse",coverage:0.5,measurements:[{family:"price",column:"price_role_fit",relationship:"5/1",swing_pair:[1,5],observed_ratio:null,nearest_target:null,tested_targets:[0.618,1,1.618]}]}};
  vm.runInContext("renderExplanation(pendingCandidate)",context);
  assert.match(node("ratio-evidence").innerHTML,/待观察/);
  assert.doesNotMatch(node("ratio-evidence").innerHTML,/0\.0000/);
  assert.match(node("ratio-evidence").innerHTML,/5\/1/);
  assert.match(node("explanation").innerHTML,/已观察关系占比/);
  context.pendingCandidate.features.profile=undefined;
  vm.runInContext("renderExplanation(pendingCandidate)",context);
  assert.match(node("explanation").innerHTML,/旧版特征列覆盖/);
  context.gannCandidate={...tracked,features:{...tracked.features,profile:"zigzag",time_models:{selected:"hybrid",basis:"calendar_days",fibonacci:{score:0.8},gann:{score:0.9}},measurements:[{family:"time",model:"gann",column:"time_cycle_fit",relationship:"duration_1",swing_pair:[1],observed_ratio:null,observed_value:30,measurement:"duration",unit:"calendar_days",basis:"calendar_days",nearest_target:30,tested_targets:[30,45,60]}]},time_references:[{method:"gann_cycle",anchor_timestamp:frozenBar.timestamp,offset:30,unit:"bars",timestamp:null,remaining_bars:8}]};
  vm.runInContext("renderExplanation(gannCandidate)",context);
  assert.match(node("ratio-evidence").innerHTML,/30\.0000 天/);
  assert.doesNotMatch(node("ratio-evidence").innerHTML,/待观察/);
  assert.match(node("time-model-summary").textContent,/江恩 90\.0%/);
  assert.match(node("time-reference-table").innerHTML,/再 8 根完成K线；具体日期待数据/);
  let visibleRange;
  context.captureRange=(range)=>{visibleRange=range;};
  context.anchoredSnapshot={...daily,analysis_id:"anchored-root",candidates:[],bars:Array.from({length:50},(_,i)=>({...frozenBar,timestamp:new Date(Date.UTC(2024,0,2+i)).toISOString()})),quality_summary:{analysis_config:{history_start:"2024-01-02T00:00:00+00:00"}}};
  vm.runInContext('state.chart={timeScale:()=>({fitContent(){},setVisibleLogicalRange:captureRange}),removeSeries(){}};',context);
  node("lookback").value="20";
  await vm.runInContext("applySnapshot(anchoredSnapshot)",context);
  assert.equal(node("history-start").value,"2024-01-02");
  assert.equal(vm.runInContext("state.analysis.bars.length",context),50);
  assert.equal(visibleRange.from,30);assert.equal(visibleRange.to,49);
  vm.runInContext("setBusy(true)",context);
  assert.equal(node("history-start").disabled,true);
  vm.runInContext("setBusy(false)",context);
  assert.equal(node("history-start").disabled,false);
  context.anchoredSnapshot.quality_summary={};
  await vm.runInContext("applySnapshot(anchoredSnapshot)",context);
  assert.equal(node("history-start").value,"");
  node("provider").value="csv";
  node("symbol").value="GC";
  node("interval").value="1d";
  context.series={symbol:"GC",interval:"1d",source:"csv:a",count:19999,start:"2000-01-03T00:00:00Z"};
  vm.runInContext('state.source=null; state.catalog=[{...series,source:"yahoo:GC"},series]; state.historyOriginChosen=false;',context);
  resolver=(url)=>{
    if(url.startsWith("/api/bars?")) return {count:1,bars:[frozenBar]};
    throw new Error("unexpected request "+url);
  };
  await vm.runInContext("loadBars()",context);
  assert.equal(new URLSearchParams(requests.at(-1).split("?")[1]).get("source"),"csv:a");
  context.series.count=20000;
  const beforeAnalysis=requests.length;
  await assert.rejects(vm.runInContext("analyze()",context),/20,000/);
  assert.equal(requests.length,beforeAnalysis);
  context.series.count=19999;
  await assert.rejects(vm.runInContext("analyze()",context),/unexpected request/);
  assert.equal(JSON.parse(requestOptions.at(-1).options.body).history_start,"2000-01-03T00:00:00Z");
  vm.runInContext('state.source=null; state.catalog.push({...series,source:"csv:b"})',context);
  const before=requests.length;
  await assert.rejects(vm.runInContext("loadBars()",context),/多份缓存/);
  node("provider").value="sina";
  await assert.rejects(vm.runInContext("loadBars()",context),/没有缓存/);
  assert.equal(requests.length,before);
  context.impulseSignals={...tracked,count_evidence:{
    wave3_launch:{level:110,status:"closed_back_inside",breakout:{close:111.2,bar_closed_at:"2024-01-02T00:00:00Z",available_at:"2024-01-03T00:00:00Z",volume_to_wave1_median:1.2},
      retest:{close:109.5,bar_closed_at:"2024-01-03T00:00:00Z",available_at:"2024-01-03T00:00:00Z"}},
    wave5_truncation:{subwaves:"unverified",followup:"original_trend_extended",event:{bar_closed_at:"2024-01-19T00:00:00Z",available_at:"2024-01-20T00:00:00Z"}},
  }};
  vm.runInContext("renderCountEvidence(impulseSignals)",context);
  assert.match(node("count-evidence").innerHTML,/突破后收盘回到原区间/);
  assert.match(node("count-evidence").innerHTML,/浪点确认后可用 2024-01-03/);
  assert.match(node("count-evidence").innerHTML,/五个子浪待核验/);
  assert.match(node("count-evidence").innerHTML,/反转情景待复核/);
  console.log("Frontend smoke: existing flows, source selection, daily boundaries and impulse evidence passed");
})().catch((error) => { console.error(error); process.exitCode = 1; });
