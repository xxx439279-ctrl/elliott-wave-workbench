'use strict';

const $ = id => document.getElementById(id);
const state = {catalog:null, source:'archive', symbol:'000001.SH', period:'quarter', scale:'arithmetic', nav:'universe',
  caseId:null, date:'', view:null, serial:0, requested:{}, selected:null, paired:[], directions:{}, trial:{}, conditions:[],
  timeline:[], tracked:null, trackRows:[], playback:false, fittedId:null, manualRef:null, drawing:false};
const formats = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2,minimumFractionDigits:2});
const fmt = value => Number.isFinite(value) ? formats.format(value) : '—';
const plus = value => Number.isFinite(value) ? `${value>0?'+':''}${fmt(value)}` : '—';
const chartColors={blue:'#92b2ff', green:'#75dfd2', light:'#c7d5e7', amber:'#ebba6d', red:'#ff7987'};

function node(tag, label='', klass='') {
  const element=document.createElement(tag);
  if(label) element.textContent=label;
  if(klass) element.className=klass;
  return element;
}
function button(label,callback,klass='') {
  const result=node('button',label,klass);
  result.addEventListener('click',callback);
  return result;
}
function option(value,label) {const result=node('option',label); result.value=value; return result;}
function status(text='') {$('busy').textContent=text;}
function active(group,value) {$(group).querySelectorAll('[data-value]').forEach(b=>b.classList.toggle('on',b.dataset.value===value));}
function api(){ return window.pywebview.api; }
function requestSettings() {
  return {predecessor:state.view?.fitId,source:state.source,symbol:state.symbol,period:state.period,scale:state.scale,case_id:state.caseId,date:state.date,
    top:Number($('limit').value),ghost:$('ghost').checked,conditions:state.conditions,trial:state.trial,
    adjust:state.source==='csv'&&state.adjustSymbol===state.symbol,track_key:state.tracked};
}
function next(kind) {return state.requested[kind]=++state.serial;}
const L=LightweightCharts;
const chart=L.createChart($('chart'),{autoSize:true,layout:{background:{color:'#101824'},textColor:'#9bacbf',fontFamily:'Segoe UI, Microsoft YaHei'},
  grid:{vertLines:{color:'#1b293b'},horzLines:{color:'#233148'}},rightPriceScale:{borderColor:'#304358',scaleMargins:{top:.13,bottom:.11}},
  timeScale:{borderColor:'#304358',rightOffset:15,barSpacing:7,timeVisible:false},crosshair:{mode:0}});
const candle = chart.addSeries(L.CandlestickSeries,{upColor:'#66d8ba',downColor:'#e47d89',borderVisible:false,wickUpColor:'#66d8ba',wickDownColor:'#e47d89'});
const space = chart.addSeries(L.LineSeries,{visible:false,priceLineVisible:false,lastValueVisible:false});
const ghost = chart.addSeries(L.CandlestickSeries,{upColor:'#7b879754',downColor:'#7b879754',borderVisible:false,wickUpColor:'#8292a14d',wickDownColor:'#8292a14d',priceLineVisible:false,lastValueVisible:false});
let allTimes=[], historyTimes=[];
const pairPlot=echarts.init($('pairChart'),null,{renderer:'canvas'});
let timelinePlot=null;
let targetsHover=[];
let pivotsHover=[];
let dragDebounce;
let playTimer;

function clearView() {
  cancelTimeline();
  state.requested.compare=++state.serial;
  state.view=null; state.selected=null; state.paired=[]; state.manualRef=null; state.tracked=null; state.trackRows=[];
  state.fittedId=null; state.timeline=[]; state.drawing=false;
  $('line').classList.remove('on'); $('canvasPane').style.cursor='';
  candle.setData([]); ghost.setData([]); space.setData([]); allTimes=[]; historyTimes=[];
  $('close').textContent='—'; $('move').textContent=''; $('quoteDate').textContent=''; $('ohlc').textContent=''; $('metadata').replaceChildren();
  $('candidates').replaceChildren(); $('targets').replaceChildren(); $('selectedRank').textContent=''; $('hover').hidden=true; $('empty').hidden=true;
  $('crossResults').replaceChildren(node('p','选择至少两个已缓存的数据源进行比较。'));
  $('alerts').textContent=''; draw(); renderPair(); renderTimeline();
}
function useSymbol(symbol, caseId=null) {
  if(!state.catalog.instruments.some(item=>item.symbol===symbol))return;
  clearView(); state.symbol=symbol; state.caseId=caseId;
  $('symbol').value=symbol; $('instrumentSymbol').textContent=symbol;
  $('title').textContent=state.catalog.instruments.find(item=>item.symbol===symbol).label;
  renderDirectory(); fit();
}
function sourceOptions() {
  $('source').replaceChildren(...Object.entries(state.catalog.sources).map(([key,value])=>option(key,value.label)));
  $('source').value=state.source;
  const item=state.catalog.sources[state.source]; $('sync').disabled=!item.live;
  $('import').textContent=state.source==='tdx'?'＋ 导入 .day 日线':state.source==='stooq'?'＋ 导入 Stooq CSV':'＋ 导入 CSV';
}
function renderDirectory() {
  if(!state.catalog)return;
  sourceOptions();
  const target=$('directory'); target.replaceChildren();
  const items=state.catalog.instruments.filter(item=>state.source in item.codes);
  $('symbols').replaceChildren(...items.map(item=>option(item.symbol,item.label)));
  if(state.nav==='cases') {
    target.append(button('作者决策库 · 事后复盘',showDecisions,'nav-row decisions'));
    for(const group of new Set(state.catalog.cases.map(item=>item.group))) {
      target.append(node('div',group,'group'));
      for(const item of state.catalog.cases.filter(item=>item.group===group)) {
        const label=state.catalog.instruments.find(x=>x.symbol===item.symbol).label;
        const entry=button('',()=>{
          state.source='archive';state.period=item.period;state.date=item.published.slice(0,10);state.trial={};
          for(const name of trialFields)$(name).value='';
          active('period',state.period);$('asof').value=state.date;useSymbol(item.symbol,item.id);
        },`nav-row ${item.id===state.caseId?'on':''}`);
        entry.dataset.case=item.id;
        entry.append(node('span',label),node('small',item.published.slice(0,10))); target.append(entry);
      }
    }
    return;
  }
  for(const group of new Set(items.map(item=>item.market))) {
    target.append(node('div',group,'group'));
    for(const item of items.filter(item=>item.market===group)) {
      const arrow=state.directions[`${state.source}/${item.symbol}`]||'';
      const entry=button('',()=>useSymbol(item.symbol),`nav-row ${item.symbol===state.symbol?'on':''}`);
      entry.dataset.symbol=item.symbol;
      entry.append(node('span',`${item.label}   ${arrow}`),node('small',item.symbol)); target.append(entry);
    }
  }
}
function fit() {
  if(!state.catalog)return;
  state.fittedId=null; $('seal').disabled=true;
  const id=next('fit'); status('正在拟合…');
  api().fit(id,requestSettings()).catch(error=>window.waveResponse({kind:'fit',id,error:String(error)}));
}

window.waveResponse = reply => {
  if(state.requested[reply.kind]!==reply.id)return;
  if(reply.error) {
    status(reply.error); if(reply.kind==='fit'&&!state.view) { $('empty').hidden=false; $('empty').textContent=reply.error; }
    if(reply.kind==='fit')stopPlayback();
    return;
  }
  const value=reply.value;
  switch(reply.kind) {
    case 'fit':
      state.fittedId=reply.id; value.fitId=reply.id; $('seal').disabled=false; applyFit(value); break;
    case 'sync':
      if(state.source===value.source && state.symbol===value.symbol){
        status(`已同步 ${value.count} 个已收盘交易日 · ${value.through}`);fit();
      }
      break;
    case 'compare': renderCross(value); break;
    case 'import': state.catalog=value.catalog;state.source=value.source;useSymbol(value.symbol);break;
    case 'adjustment':
      if(state.source==='csv'&&state.symbol===state.adjustPending){state.adjustSymbol=state.symbol;fit();}
      break;
    case 'seal': status('快照已封存 · '+value);break;
  }
};

function updateCandles(data) {
  historyTimes=data.bars.map(bar=>bar.time);
  const ghostBars=data.ghost.filter(bar=>bar.time>historyTimes.at(-1));
  const known=new Set([...historyTimes,...ghostBars.map(bar=>bar.time)]);
  let projectDate=new Date(historyTimes.at(-1)+'T00:00:00Z');
  const projects=[];
  for(let i=0;i<20;i++) {
    if(state.period==='week')projectDate.setUTCDate(projectDate.getUTCDate()+7);
    else projectDate.setUTCMonth(projectDate.getUTCMonth()+(state.period==='month'?1:3),1);
    const date=projectDate.toISOString().slice(0,10);
    if(!known.has(date)&&!ghostBars.length)projects.push({time:date});
  }
  allTimes=[...historyTimes,...ghostBars.map(bar=>bar.time),...projects.map(bar=>bar.time)].sort();
  candle.setData(data.bars.map(bar=>({time:bar.time,open:bar.open,low:bar.low,high:bar.high,close:bar.close,
    ...(!bar.closed?{color:bar.close>=bar.open?'#4da793':'#b85e6c',wickColor:'#e3ba77'}:{})})));
  ghost.setData(ghostBars.map(({time,open,low,high,close})=>({time,open,low,high,close})));
  space.setData(projects);
}
function applyFit(data) {
  const prior=state.view; state.view=data;
  const follow=$('followScenario').checked;
  const currentRow=data.engine.find(row=>row.key===(follow?data.scenario.current:state.selected))||data.engine[0];
  if(!prior||data.scenario.previous!==prior.scenario.current||data.scenario.day<=prior.scenario.day){
    if(data.scenario.day!==prior?.scenario.day||data.scenario.current!==prior?.scenario.current)state.switches=[];
  }
  state.switches=(state.switches||[]).filter(s=>s.day<data.scenario.day);
  state.switches.push(data.scenario);
  $('switchLog').textContent='切换记录 · '+state.switches.length;
  state.selected=currentRow?.key||null;
  state.paired=state.paired.filter(key=>data.engine.some(row=>row.key===key));
  $('empty').hidden=!!data.engine.length; $('empty').textContent='截面暂无满足结构规则的候选';
  $('title').textContent=data.title; $('instrumentSymbol').textContent=data.symbol;
  $('quoteDate').textContent=data.last_bar.last_session;
  $('close').textContent=fmt(data.bars.at(-1).close);
  candleValues(data.bars.at(-1));
  const pct=(data.bars.at(-1).close/data.bars.at(-2).close-1)*100;
  $('move').textContent=`${plus(pct)}% · 较前一根`;
  const breakdown=data.last_bar.closed?'末根已收盘':`截至 ${data.last_bar.last_session} 未收盘合成 · ${data.engine_policy.edge_confirmation_sessions} 日右侧缓冲`;
  $('metadata').replaceChildren();
  for(const [index,text] of [`${data.source} · ${data.file_sha256.slice(0,12)}`, data.scale==='log'?'对数坐标':'算术坐标',
    data.applied_adjustments.length?`局部 PIT 复权 · ${data.applied_adjustments.length} 项`:data.basis.endsWith('raw')?'不复权':data.basis,breakdown].entries()) {
    const el=node('span',text,`chip ${index===3&&!data.last_bar.closed?'hot':''}`);
    if(!index)el.title=`${data.source_origin}\n数据文件 ${data.file_sha256}\n实际拟合输入 ${data.pit_sha256}`;
    $('metadata').append(el);
  }
  if(Object.keys(data.request.trial).length)$('metadata').append(node('span','临时试算','chip hot'));
  state.timeline=data.days;
  const focus=state.timeline.findLastIndex(day=>day<=(state.date||state.timeline.at(-1)));
  $('timeline').max=state.timeline.length-1;
  $('timeline').value=Math.max(0,focus);
  $('timelineDate').textContent=state.timeline[$('timeline').value]||'';
  $('asof').value=state.date||data.as_of.slice(0,10);
  candle.priceScale().applyOptions({mode:state.scale==='log'?L.PriceScaleMode.Logarithmic:L.PriceScaleMode.Normal});
  updateCandles(data);
  if(!prior || prior.request.period!==data.request.period || $('ghost').checked!==!!prior.request.ghost) zoom();
  if(currentRow)state.directions[`${state.source}/${state.symbol}`]=currentRow.direction==='up'?'↗':'↘';
  if(state.tracked) {
    const row=data.tracking;
    const stamp=data.as_of.slice(0,10);
    state.trackRows=state.trackRows.filter(item=>item.date!==stamp);
    state.trackRows.push({date:stamp,rank:row?.rank??null,score:row?.score??null,without:row?.without??null});
    state.trackRows.sort((a,b)=>a.date.localeCompare(b.date));
  }
  status(data.notice||`${data.daily_n.toLocaleString('zh-CN')} 个交易日 · ${data.engine.length} 个候选`);
  $('adjustImport').hidden=state.source!=='csv'||data.basis!=='equity_raw';
  $('adjustImport').textContent=state.adjustSymbol===state.symbol?'关闭局部复权':'导入局部复权';
  renderDirectory();renderCandidates();renderSelected();renderPair();renderTimeline();
  if(state.playback)playTimer=setTimeout(playNext,340);
}
function selected(){return state.view?.engine.find(row=>row.key===state.selected);}
function forecastAutoscale(base) {
  const info=base(),row=selected();
  const visible=chart.timeScale().getVisibleLogicalRange(),last=historyTimes.length-1;
  if(!info||!row||!visible||visible.to<last||visible.from>last)return info;
  const prices=row.projection.targets.flatMap(t=>[t.low,t.high]);
  prices.push(...row.projection.boundaries.flatMap(b=>[b.as_of_price,b.band_start]),row.projection.confirm?.price);
  const levels=prices.filter(price=>Number.isFinite(price)&&price>0);
  return {...info,priceRange:{minValue:Math.min(info.priceRange.minValue,...levels),
    maxValue:Math.max(info.priceRange.maxValue,...levels)}};
}
function candleValues(bar, future=false) {
  $('ohlc').textContent=bar?`${future?'幽灵 · ':''}开 ${fmt(bar.open)}　高 ${fmt(bar.high)}　低 ${fmt(bar.low)}　收 ${fmt(bar.close)}`:'';
}
function renderCandidates() {
  const items=$('candidates');items.replaceChildren();
  for(const row of state.view?.engine||[]) {
    const wrap=node('div','','candidate-wrap'), check=document.createElement('input');
    check.type='checkbox';check.checked=state.paired.includes(row.key);check.ariaLabel=`比较第 ${row.rank} 名`;
    check.onchange=()=>{state.paired=check.checked?[...state.paired.filter(v=>v!==row.key).slice(-1),row.key]:state.paired.filter(v=>v!==row.key);renderCandidates();renderPair();draw();};
    const entry=button('',()=>{state.selected=row.key;renderCandidates();renderSelected();},`candidate ${row.key===state.selected?'on':''}`);
    const {route,risk}=state.view.audit_labels;
    entry.append(node('strong',String(row.rank).padStart(2,'0')),node('span',`${row.family_label} · ${row.wave} ${row.direction==='up'?'↗':'↘'}`),
      node('span',fmt(row.score)),node('span',`原始 ${row.before_dedup_rank??'—'} · ${route[row.route]||row.route} · ${risk[row.risk_state]||row.risk_state}`, 'details'));
    wrap.append(check,entry); items.append(wrap);
  }
}
async function showDecisions(){
  const records=await api().casebook();
  const list=node('section','','caseHistory');
  const names={rounded:'整数映射',anchors:'端点',direction:'仅方向',parent:'父浪起点与方向',boundary:'仅边界',proxy:'代理',tentative:'暂定'};
  const call=c=>c?`${c.families.join('/')||'未定型'} ${c.wave} ${c.direction==='up'?'↑':'↓'}`:'未给主浪';
  for(const r of records){
    const o=r.observation,b=node('details');
    b.append(node('summary',`${r.published}  ${r.author} · ${r.symbol} · ${names[r.scope]}`));
    const lines=[`主选 ${call(o.main)} · 可见行情截至 ${o.last}`,...(o.alternatives||[]).map(a=>'备选 '+call(a)),
      ...(o.anchors||[]).map(p=>`${p.label||''} ${p.date} · ${fmt(p.price)}`),
      ...(o.tentative_anchors||[]).map(p=>`暂定 ${p.date} · ${fmt(p.price)}`),
      o.note,o.anchor_note,o.no_alternative,o.no_level,
      o.invalidation?`作者条件 ${o.invalidation.operator} ${o.invalidation.price} · 首次触发 ${r.outcome.breach||'归档内未见'}`:'',
      r.previous_id?'同作者上条 '+r.previous_id:'',
      r.outcome.end?`事后 63 日 · ${r.outcome.end} · ${plus(r.outcome.change*100)}%`:'',...o.sources];
    for(const line of lines.filter(Boolean))b.append(node('p',line));
    list.append(b);
  }
  modal('作者决策库 · 仅供事后复盘',[list],()=>{});
}
function drawForest(row){
  const section=node('section','','waveTree forest');
  const frames={day:'日',week:'周',month:'月'};
  const patterns={impulse:'推动',flat:'平台',zigzag:'锯齿',triangle:'收敛三角'};
  const signals={third_expansion:'三浪速度扩张',fifth_divergence:'五浪速度衰减',alternation:'二四回撤差异',b_retracement:'B 回撤贴合',c_drive:'C 相对速度',contraction:'振幅收缩'};
  function branch(a,title=''){
    const item=node('details');
    item.append(node('summary',`${title}${frames[a.frame]}线 · ${patterns[a.pattern]} · ${fmt(a.quality)}`));
    for(const p of a.points)item.append(node('div',`${p.date} ${p.kind==='high'?'高':'低'} ${fmt(p.price)}`));
    for(const c of a.children)item.append(branch(c.best,`第 ${c.leg} 段 · `));
    return item;
  }
  section.append(node('strong',`独立数浪 · 跨周期 ${fmt(row.score_terms.cross_frame)} / 2`));
  for(const [f,s] of Object.entries(state.view.frames)){
    const group=node('details');
    group.append(node('summary',`${frames[f]}线 · ${s.count} 个结构 · ${s.linked} 个有子段`));
    for(const a of s.recent)group.append(branch(a,'近期完成 · '));
    section.append(group);
  }
  if(!row.forest.links.length)section.append(node('div','暂无同端点、同角色的低级别方案'));
  if(row.forest.missing?.length)section.append(node('div','缺少严格子段 · '+row.forest.missing.join('、')));
  for(const link of row.forest.links){
    const group=node('details');
    group.append(node('summary',`${link.leg} 浪 · ${link.count} 种匹配，最多展示 3 种`));
    link.alternatives.forEach((a,i)=>group.append(branch(a,i?'备选 · ':'联合选择 · ')));
    section.append(group);
  }
  section.append(node('div','行为特征 · 仅观察，未计入得分'));
  for(const [k,v] of Object.entries(row.forest.signals))section.append(node('div',signals[k]+' '+plus(v)));
  $('targets').append(section);
}
const switchNames={initial:'起始截面',empty:'无可用方案',ambiguous:'反向同分，暂停选择',hold:'保留原方案',unavailable:'原路径离开活跃池',breakout:'五日突破且领先至少 3 分',confirmed:'连续两日领先至少 1 分',pending:'等待第二日确认',narrow:'分差小于 1 分，保留原案'};
function shortPath(value){
  if(!value)return '待定';
  const [f,w,d,...dates]=value.split('/');
  const label={impulse:'推动',zigzag:'锯齿',flat:'平台',contracting_triangle:'三角形'}[f]||f.toUpperCase();
  return label+' '+w+(d==='up'?' ↗':' ↘')+' · '+dates[0];
}
function renderChoice(row) {
  const rival=state.view.engine[row.rank===1?1:0];
  const box=node('section','','waveTree choice');
  const s=state.view.scenario;
  box.append(node('strong','动态主案 · '+shortPath(s.current)),node('div',switchNames[s.reason]));
  if(s.current&&!state.view.engine.some(r=>r.key===s.current))box.append(node('div','主案在展示范围外，下方为选中候选'));
  if(s.ties.length>1)box.append(node('div','同分路径 '+s.ties.length+' 条，保留备选'));
  if(row.contrast){
    const c=row.contrast;
    const words={prior_break:'站上前段极值',failed_break:'突破前段后回落',countertrend:'仍受前段压制',extension:'延长',overlap:'回入首段区域',acceleration:'速度扩张',fade:'速度减弱',terminal_reversal:'五段后深度回撤'};
    box.append(node('strong',c.preference==='open'?'第 3 浪 / C 浪 · 证据不足':'结构倾向 · '+c.preference+' 浪'));
    if(c.challenged)box.append(node('div','多个周期只找到调整结构，驱动细分待确认'));
    if(c.peak_day)box.append(node('div',`阶段极值 ${c.peak_day} · 对数幅度比 ${fmt(c.extension)}`));
    for(const [name,v] of Object.entries(c.votes))box.append(node('div',words[name]+' · 支持 '+(v>0?'3':'C')));
  }
  box.append(node('strong','方案取舍'));
  if(row.support){
    const s=row.support;
    box.append(node('div',`${s.mode==='nested'?'末浪细分':'末组结构'}与 ${s.start} 起的 ${s.family} ${s.wave} 端点一致 · +${fmt(row.score_terms.nested_support)}`));
  }
  if(row.score_terms.duration_conflict<0)box.append(node('div',`${row.timing.leg} 内同类子浪最长与最短相差 ${fmt(row.timing.ratio)} 倍`));
  if(row.score_terms.peer_timing<0)box.append(node('div',`同级同向段时长比 ${fmt(row.timing.peer_ratio)} 倍`));
  if(rival){
    const gap=row.score-rival.score;
    const margin=Math.abs(gap)<.01?gap.toFixed(5):plus(gap);
    const diff=Object.entries(row.score_terms).map(([k,v])=>[k,v-rival.score_terms[k]]);
    const signed=diff.sort((a,b)=>b[1]-a[1]);
    box.append(node('div',`对比 #${rival.rank} ${rival.family_label} ${rival.wave} · ${margin} 分`));
    if(gap===0)box.append(node('strong','同分并列 · 序号不代表优先级'));
    else if(Math.abs(gap)<1)box.append(node('strong','分差不足 1 分 · 保留两案'));
    for(const [k,v] of [signed[0],signed.at(-1)])if(Math.abs(v)>=.005)
      box.append(node('div',`${v>0?'优势':'劣势'} · ${state.view.terms[k]||k} ${plus(v)}`));
  }
  $('targets').append(box);
}
function renderTree(row) {
  const reason={pending:'等待方向确认',short:'日线不足',outside:'区间越界',limit:'已到深度上限',unresolved:'无合规细分'};
  const pattern={impulse:'五浪推动',flat:'平台',zigzag:'锯齿'};
  const tree=node('section','','waveTree');
  tree.append(node('strong',`内部细分 · ${fmt(row.score_terms.child_structure)} / 2`));
  function branch(wave, prefix) {
    const key=prefix+wave.label;
    const box=node('details');
    const title=node('summary',`${key} · ${wave.expected} 段${wave.open?' · 进行中':''} · ${Math.round(wave.quality*100)}%`);
    const span=p=>p?`${p.date}  ${fmt(p.price)}`:'待定';
    box.append(title,node('div',span(wave.start)),node('div','→ '+span(wave.end)),
      node('div',pattern[wave.pattern]||reason[wave.state]));
    box.wave=wave;
    box.addEventListener('toggle',()=>draw());
    for(const child of wave.children)box.append(branch(child,key+'.'));
    return box;
  }
  for(const wave of row.subdivisions)tree.append(branch(wave,''));
  $('targets').append(tree);
}
function renderSelected() {
  const row=selected();$('targets').replaceChildren();$('selectedRank').textContent=row?`#${row.rank} · ${row.projection.stage}`:'';
  candle.applyOptions({autoscaleInfoProvider:forecastAutoscale});
  if(!row){draw();return;}
  renderChoice(row);
  renderTree(row);
  drawForest(row);
  for(const target of row.projection.targets) {
    const box=node('div','','target-row');
    box.append(node('span',target.label),node('b',target.state||`${fmt(target.low)}–${fmt(target.high)}`),
      node('small',target.state?'':`${plus(target.distance_pct)}% · ${target.time_window.join('–')} 根 · ${target.passed?'已越过':target.formula}`));
    box.title=target.formula||target.state; $('targets').append(box);
  }
  for(const bound of row.projection.boundaries) {
    const hard=bound.scope!=='b_retracement'&&bound.scope!=='triangle_adverse_channel';
    const box=node('div','',`target-row ${hard?'hard':'warning'}`);
    const name=bound.scope==='author_scenario'?'外挂失效':hard?'结构失效':bound.ratio?`${bound.ratio} 预警`:'三角轨道';
    box.append(node('span',name),node('b',`${bound.operator} ${fmt(bound.as_of_price)}`),
      node('small',`${plus(bound.distance_pct)}% · 盈亏比 ${fmt(bound.reward_to_risk)}${bound.required_closes?` · ${bound.required_closes} 次收盘`:''}`));
    $('targets').append(box);
  }
  if(row.projection.confirm)$('targets').append(node('div',`确认参考 ${row.projection.confirm.operator||''} ${fmt(row.projection.confirm.price)}`,'tab-description'));
  if(row.risk_deduction)$('targets').append(node('div',`预警扣分 ${fmt(row.risk_deduction)} · 相对未启用预警带排名 ${plus(row.band_rank_delta)}`,'tab-description'));
  for(const event of state.view.hard_veto_events.filter(item=>item.boundary.scope==='author_scenario')) {
    $('targets').append(node('div',`外挂已触发 · ${event.event_day} · ${event.wave} ${fmt(event.boundary.price)}`,'tab-description'));
  }
  draw();
}

function zoom() {
  if(!historyTimes.length)return;
  const end=historyTimes.length-1;
  chart.timeScale().setVisibleLogicalRange({from:Math.max(-2,end-115),to:end+Math.min(19,Math.max(12,end*.3))});
  draw();
}
function timeIndex(value) {
  let lo=0,hi=historyTimes.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(historyTimes[mid]<=value)lo=mid+1;else hi=mid;}
  return Math.max(0,lo-1);
}
function draw() {
  const canvas=$('overlay'), pane=$('canvasPane'), size=window.devicePixelRatio||1;
  if(canvas.width!==Math.round(pane.clientWidth*size) || canvas.height!==Math.round(pane.clientHeight*size)){
    canvas.width=Math.round(pane.clientWidth*size);canvas.height=Math.round(pane.clientHeight*size);
  }
  const ctx=canvas.getContext('2d'); ctx.setTransform(size,0,0,size,0,0); ctx.clearRect(0,0,pane.clientWidth,pane.clientHeight);
  targetsHover=[];
  pivotsHover=[];
  const row=selected();if(!row||!historyTimes.length)return;
  const scale=chart.timeScale(), x=index=>scale.logicalToCoordinate(index), y=price=>candle.priceToCoordinate(price);
  const width=scale.width()||pane.clientWidth-58,h=pane.clientHeight-27,cut=x(historyTimes.length-1);
  if(cut==null)return;
  ctx.save();ctx.beginPath();ctx.rect(0,0,width,h);ctx.clip();
  const coord=p=>[x(p.index??timeIndex(p.date)),y(p.price)];
  const valid=(a,b)=>[...a,...b].every(Number.isFinite);
  function line(a,b,color,dash=[],thick=1) {
    if(!valid(a,b))return;
    ctx.beginPath();ctx.strokeStyle=color;ctx.lineWidth=thick;ctx.setLineDash(dash);ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke();ctx.setLineDash([]);
  }
  function text(message,a,color) {
    if(!a.every(Number.isFinite))return;
    ctx.font='11px Segoe UI, Microsoft YaHei';ctx.lineJoin='round';ctx.lineWidth=4;ctx.strokeStyle='#101824';ctx.strokeText(message,...a);ctx.fillStyle=color;ctx.fillText(message,...a);
  }
  function point(p,color,diamond=false) {
    const [a,b]=coord(p);if(!Number.isFinite(a)||!Number.isFinite(b))return;
    ctx.beginPath();ctx.strokeStyle=color;ctx.fillStyle=diamond?'#101824':color;ctx.lineWidth=1.5;
    if(diamond){ctx.moveTo(a,b-6);ctx.lineTo(a+6,b);ctx.lineTo(a,b+6);ctx.lineTo(a-6,b);ctx.closePath();}
    else ctx.arc(a,b,3,0,Math.PI*2);
    ctx.fill();ctx.stroke();
  }
  function path(points,color,dash,labels) {
    points.forEach((p,i)=>{
      if(i)line(coord(points[i-1]),coord(p),color,p.provisional?[3,4]:dash,labels?2:1.25);
      point(p,color,p.provisional);
      if(labels){const [a,b]=coord(p); if(a!=null&&b!=null){text(`${p.label}${p.provisional?' 暂定':''}${p.candles?` · ${plus(p.swing)} / ${p.candles}K`:''}`,[a+5,b+(p.kind==='high'?-9:14)],color);pivotsHover.push({x:a,y:b,point:p,family:row.family_label});}}
      else if(p.provisional){const [a,b]=coord(p);if(a!=null&&b!=null)text(`${p.label} · 暂定`,[a+6,b-7],color);}
    });
  }
  if($('pivots').checked)for(const item of state.view.pivot_pool)point(item,'#65799399');
  if($('reference').checked) {
    const rows=(state.manualRef||state.view.reference).filter(p=>p.date<=state.view.last_bar.last_session).slice().sort((a,b)=>a.date.localeCompare(b.date));
    path(rows,'#8598bcbb',[3,5],false);
  }
  const comparison=state.view.engine.find(r=>r.key!==row.key&&state.paired.includes(r.key));
  if(comparison)path(comparison.confirmed_points,'#b0a0c0ac',[4,6],false);
  path(row.confirmed_points,chartColors.blue,[],true);
  const terminal=row.forming_point;
  if(terminal){const p={...terminal,label:row.wave,provisional:true};path([row.confirmed_points.at(-1),p],chartColors.blue,[4,5],false);}
  for(const el of document.querySelectorAll('.waveTree details[open]')) {
    if(!el.getClientRects().length || !el.wave.children.length)continue;
    const children=el.wave.children;
    path([el.wave.start,...children.map(c=>c.end)],chartColors.green,[3,2],false);
    for(const child of children.slice(0,-1)){
      const [a,b]=coord(child.end);
      if(Number.isFinite(a)&&Number.isFinite(b))text(child.label,[a+3,b+11],chartColors.green);
    }
  }
  if(Number.isFinite(cut)&&cut>=0&&cut<width) {
    ctx.fillStyle='#60769012';ctx.fillRect(cut,0,width-cut,h);
    line([cut,0],[cut,h],'#627b9b77',[3,5]);text('PIT',[cut+4,14],chartColors.light);
  }
  const knownConditions=state.view.conditions.filter(rule=>rule.symbol===state.symbol&&rule.known_at<=state.view.as_of)
    .filter(rule=>!row.projection.boundaries.some(bound=>bound.scope==='author_scenario'&&bound.price===rule.price));
  const artist=knownConditions.map(rule=>({...rule,scope:'author_scenario',as_of_price:rule.price}));
  for(const boundary of [...row.projection.boundaries,...artist]) {
    const base=y(boundary.as_of_price); if(!Number.isFinite(base))continue;
    const auto=boundary.scope==='b_retracement'||boundary.scope==='triangle_adverse_channel';
    const start=y(boundary.band_start);
    if(Number.isFinite(start)) {
      const min=Math.max(0,Math.min(base,start)),delta=Math.max(0,Math.min(h,Math.max(base,start))-min);
      ctx.fillStyle=boundary.prewarning?.progress?'#f4b24c37':'#f4b24c1c';ctx.fillRect(0,min,width,delta);
      if(delta&&boundary.prewarning?.progress){ctx.save();ctx.beginPath();ctx.rect(0,min,width,delta);ctx.clip();for(let x=0;x<width+delta;x+=10)line([x,min],[x-delta,min+delta],'#edb45651');ctx.restore();}
    }
    if(boundary.line?.length===2){const [a,b]=boundary.line.map(coord);line(a,b,chartColors.amber,[4,5]);line(b,[cut,base],chartColors.amber,[4,5]);}
    else line([0,base],[width,base],auto?chartColors.amber:chartColors.red,auto?[4,4]:[],1.1);
    text(`${auto?'预警':boundary.scope==='author_scenario'?'外挂':'硬失效'} ${fmt(boundary.as_of_price)}`,[5,base-4],auto?chartColors.amber:chartColors.red);
  }
  if(row.projection.confirm?.price){const pos=y(row.projection.confirm.price);line([cut,pos],[width,pos],'#a4b8dc',[2,4]);text('确认参考',[cut+7,pos-5],'#b1c7de');}
  const cutoffIndex=historyTimes.length-1;
  for(const target of row.projection.targets.filter(target=>Number.isFinite(target.price))) {
    const low=y(target.low),high=y(target.high),central=y(target.price),room=width-cut;
    if(![low,high,central].every(Number.isFinite)||room<=12)continue;
    const t0=x(cutoffIndex+target.time_window[0]),t1=x(cutoffIndex+target.time_window[1]);
    const left=cut+5,right=Math.min(width,Math.max(left+42,t1??width));
    ctx.fillStyle='#74dece20';ctx.fillRect(left,high,right-left,Math.max(3,low-high));
    if(t0!=null){const a=Math.min(right,Math.max(left,t0));ctx.fillStyle='#74dece2b';ctx.fillRect(a,high,Math.max(0,right-a),Math.max(3,low-high));}
    line([left,central],[right,central],chartColors.green,[4,5]);
    text(`${target.label} ${fmt(target.price)}`,[left+3,central-4],chartColors.green);
    targetsHover.push({left,right,high:Math.min(high,central-7),low:Math.max(low,central+7),target});
  }
  const anchor=terminal?.price??row.projection.origin.price;
  const sign=row.direction==='up'?1:-1;
  const preferred=[row.projection.targets[1],row.projection.targets[2],row.projection.targets[0]];
  const main=preferred.find(target=>!target.passed&&(target.price-anchor)*sign>0);
  const start=[cut,y(anchor)];
  const end=main?[Math.min(width-14,x(cutoffIndex+Math.max(4,main.time_window?.[0]??4))??width-14),y(main.price)]:[null,null];
  if(end[0]>start[0]&&valid(start,end)) {
    line(start,end,chartColors.green,[6,5],1.7);
    const angle=Math.atan2(end[1]-start[1],end[0]-start[0]);
    for(const d of [-.46,.46])line(end,[end[0]-10*Math.cos(angle+d),end[1]-10*Math.sin(angle+d)],chartColors.green,[],1.7);
  }
  ctx.restore();
}
chart.timeScale().subscribeVisibleLogicalRangeChange(()=>requestAnimationFrame(draw));
chart.subscribeCrosshairMove(event=>{
  const history=event.seriesData.get(candle), future=event.seriesData.get(ghost);
  candleValues(history||future||state.view?.bars.at(-1), !history&&!!future);
});
new ResizeObserver(()=>{draw();pairPlot.resize();timelinePlot?.resize();}).observe(document.querySelector('main'));
$('canvasPane').onpointermove=event=>{
  const rect=$('canvasPane').getBoundingClientRect(),px=event.clientX-rect.left,py=event.clientY-rect.top;
  const hit=targetsHover.find(box=>px>=box.left&&px<=box.right&&py>=box.high&&py<=box.low);
  const pivot=pivotsHover.find(p=>Math.hypot(px-p.x,py-p.y)<10);
  $('hover').hidden=!hit&&!pivot;
  if(hit){const t=hit.target;$('hover').textContent=`${t.label} · ${fmt(t.price)}\n${t.formula}\n距收盘 ${plus(t.distance_pct)}% · ${t.time_window.join('–')} 根`; $('hover').style.cssText=`left:${Math.max(4,Math.min(rect.width-236,px+8))}px;top:${Math.max(3,py-65)}px`;}
  else if(pivot){const p=pivot.point;$('hover').textContent=`${pivot.family} · ${p.label} · ${fmt(p.price)}\n${p.date}${p.candles?` · 段幅 ${plus(p.swing)} · ${p.candles} 根`:''}`; $('hover').style.cssText=`left:${Math.max(4,Math.min(rect.width-236,px+8))}px;top:${Math.max(3,py-55)}px`;}
};
$('canvasPane').onpointerleave=()=>{$('hover').hidden=true;};

function plotOptions() {return {animation:false,textStyle:{color:'#bac9da',fontSize:10},tooltip:{trigger:'axis'},
  grid:{top:8,right:36,bottom:23,left:54},xAxis:{axisLabel:{color:'#a9bfd3'},splitLine:{lineStyle:{color:'#29374a'}}},
  yAxis:{axisLabel:{color:'#a9bfd3'},splitLine:{lineStyle:{color:'#29374a'}}}};}
function renderPair() {
  const rows=state.paired.map(key=>state.view?.engine.find(row=>row.key===key)).filter(Boolean);
  pairPlot.clear();
  $('pairText').textContent=rows.length===2?`#${rows[0].rank} − #${rows[1].rank} · 统一分差 ${plus(rows[0].score-rows[1].score)}`:'在榜单中勾选两个候选查看分差。';
  if(rows.length!==2)return;
  const a=rows[0].pairwise_terms,b=rows[1].pairwise_terms;
  const values=[...new Set([...Object.keys(a),...Object.keys(b)])].map(key=>[state.view.terms[key]||key,(a[key]||0)-(b[key]||0)]);
  values.sort((a,b)=>Math.abs(b[1])-Math.abs(a[1]));
  const config=plotOptions();config.grid.left=128;
  pairPlot.setOption({...config,xAxis:{...config.xAxis,type:'value'},yAxis:{...config.yAxis,type:'category',inverse:true,data:values.map(v=>v[0])},
    series:[{type:'bar',data:values.map(v=>({value:v[1],itemStyle:{color:v[1]>=0?'#69cfc4':'#eb8192'}}))}]});
}
function renderTimeline() {
  const data=state.view;
  state.timeline=data?.days||[];
  const slider=$('timeline'), seek=data?.as_of.slice(0,10)||'';
  let index=state.timeline.findIndex(day=>day>=seek); if(index<0)index=Math.max(0,state.timeline.length-1);
  slider.max=Math.max(0,state.timeline.length-1);slider.value=index;slider.disabled=!state.timeline.length;
  $('timelineDate').textContent=seek; $('track').disabled=!selected();
  if($('play').hidden)return;
  timelinePlot??=echarts.init($('timelineChart'));
  timelinePlot.clear();
  if(!state.trackRows.length)return;
  const config=plotOptions();
  timelinePlot.setOption({...config,xAxis:{...config.xAxis,type:'category',data:state.trackRows.map(item=>item.date)},
    yAxis:[{...config.yAxis,type:'value',name:'分数',scale:true},{...config.yAxis,type:'value',name:'排名',inverse:true,min:1,minInterval:1}],
    series:[{name:'分数',type:'line',itemStyle:{color:chartColors.green},data:state.trackRows.map(i=>i.score)},
      {name:'发布排名',type:'line',yAxisIndex:1,itemStyle:{color:chartColors.blue},data:state.trackRows.map(i=>i.rank)},
      {name:'无预警排名',type:'line',yAxisIndex:1,lineStyle:{type:'dashed'},itemStyle:{color:chartColors.amber},data:state.trackRows.map(i=>i.without)}]});
}
function seek(day){if(!day)return;state.date=day;$('asof').value=day;fit();}
function stopPlayback(){clearTimeout(playTimer);state.playback=false;$('playButton').textContent='播放';}
function cancelTimeline(){clearTimeout(dragDebounce);stopPlayback();}
function playNext() {
  if(!state.playback||!state.timeline.length)return;
  const index=Number($('timeline').value), step=$('step').value;
  let next=index+1;
  if(step!=='day'){
    const target=new Date(state.timeline[index]+'T00:00:00Z');
    if(step==='week')target.setUTCDate(target.getUTCDate()+7);else target.setUTCMonth(target.getUTCMonth()+1);
    next=state.timeline.findIndex((d,i)=>i>index&&d>=target.toISOString().slice(0,10));
  }
  if(next<0||next>=state.timeline.length){stopPlayback();return;}
  seek(state.timeline[next]);
}

function field(label,control) {const row=node('label',label); row.append(control);return row;}
function input(type,value='') {const element=document.createElement('input');element.type=type;element.value=value;return element;}
function select(values) {const element=node('select');element.append(...values.map(p=>option(...p)));return element;}
function modal(title,fields,action) {
  const box=$('modal');$('modalTitle').textContent=title;$('modalBody').replaceChildren(...fields);box.returnValue='';
  box.querySelector('form').onsubmit=event=>{
    event.preventDefault();
    const decision=event.submitter?.value||'cancel';
    box.close(decision);
    if(decision==='ok')Promise.resolve().then(action).catch(error=>status(String(error)));
  };
  box.showModal();
}
function notebook(tab) {
  active('dockTabs',tab);
  for(const id of ['pair','play','cross','trial'])$(id).hidden=id!==tab;
  document.querySelector('main').classList.remove('dock-closed');
  requestAnimationFrame(()=>{if(tab==='pair'){pairPlot.resize();renderPair();}if(tab==='play')renderTimeline();});
}
function renderCross(pairs) {
  notebook('cross');const block=$('crossResults');block.replaceChildren();
  if(pairs.length)block.append(node('p',`统一截断时点 ${pairs[0].as_of.replace('T',' ')}`));
  const table=node('table'),header=node('tr');
  for(const title of ['比较源','历史起点 · 重叠','缺失日','最高差 · 日期','最低差 · 日期','Top-3 · 主目标'])header.append(node('th',title));
  table.append(header);
  for(const pair of pairs) {
    const row=node('tr');
    const diff=kind=>pair.deviations[kind]?`${plus(pair.deviations[kind].difference)} · ${pair.deviations[kind].day}`:'—';
    const main=pair.targets.map(t=>fmt(t[1]?.price)).join(' / ');
    for(const value of [pair.sources.join(' / '),`${pair.starts.join(' / ')} · ${pair.overlap}`,pair.missing.join(' / '),
      diff('high'),diff('low'),`${pair.same_top3?'一致':'不同'} · ${main}`])row.append(node('td',value));
    row.lastChild.title=pair.top3.map(legs=>legs.map(row=>row.join(' ')).join(' · ')).join('\n');table.append(row);
  }
  block.append(table);
  const alerts=pairs.flatMap(pair=>pair.alerts);
  $('alerts').textContent=alerts.length?`数据告警 · ${alerts.length} 处共同交易日跨越阈值`:'';
  if(alerts.length)block.append(node('div',alerts.slice(0,20).sort((a,b)=>a.day.localeCompare(b.day)).map(a=>`${a.day} ${a.kind} ${fmt(a.price)}`).join(' · ')));
  status('跨源对照已完成');
}

for(const id of ['period','scale','navTabs','dockTabs'])$(id).addEventListener('click',event=>{
  const value=event.target.dataset.value;if(!value)return;
  if(id==='navTabs'){state.nav=value;active(id,value);renderDirectory();return;}
  if(id==='dockTabs'){notebook(value);return;}
  cancelTimeline();state[id]=value;active(id,value);
  if(id==='scale'){chart.priceScale('right').applyOptions({mode:value==='log'?L.PriceScaleMode.Logarithmic:L.PriceScaleMode.Normal});requestAnimationFrame(draw);}
  fit();
});
$('source').onchange=()=>{
  state.date=state.date||state.view?.as_of.slice(0,10)||'';
  state.source=$('source').value;
  if(state.source==='equity'){
    state.date='';state.period='month';active('period',state.period);$('asof').value='';
    state.nav='universe';active('navTabs',state.nav);
    useSymbol(state.catalog.instruments.find(x=>x.codes.equity).symbol);return;
  }
  if(state.source==='archive'&&!state.catalog.instruments.find(x=>x.symbol===state.symbol)?.codes.archive){
    useSymbol(state.catalog.instruments.find(x=>x.codes.archive).symbol);return;
  }
  clearView();renderDirectory();fit();
};
$('symbol').onchange=()=>{
  const value=$('symbol').value.trim().toUpperCase();
  const item=state.catalog.instruments.find(item=>item.symbol===value||item.label===value);
  if(item)useSymbol(item.symbol);else{status('未找到该标的。');$('symbol').value=state.symbol;}
};
$('asof').onchange=()=>{cancelTimeline();seek($('asof').value);};
$('latest').onclick=()=>{cancelTimeline();state.date='';state.caseId=null;$('asof').value='';fit();};
$('zoom').onclick=zoom;
$('limit').onchange=fit;
$('pivots').onchange=draw;
$('reference').onchange=draw;
$('ghost').onchange=fit;
$('leftToggle').onclick=()=>{const collapsed=document.querySelector('main').classList.toggle('left-closed');$('leftToggle').textContent=collapsed?'›':'‹';};
$('dockToggle').onclick=()=>{const collapsed=document.querySelector('main').classList.toggle('dock-closed');$('dockToggle').textContent=collapsed?'⌃':'⌄';};
$('sync').onclick=()=>{status('正在同步行情…'); api().sync(next('sync'),state.source,state.symbol,false);};
$('referenceImport').onclick=async()=>{
  try{const file=await api().open_file('reference');if(file){state.manualRef=await api().import_reference(file);$('reference').checked=true;draw();}}
  catch(error){status(String(error));}
};
$('compare').onclick=()=>{
  const item=state.catalog?.instruments.find(item=>item.symbol===state.symbol);if(!item)return;
  const keys=Object.keys(item.codes);
  const fields=keys.map(key=>{const box=input('checkbox');box.value=key;box.checked=key===state.source;return [key,box];});
  modal('跨源核对',fields.map(([key,control])=>field(state.catalog.sources[key].label,control)),()=>{
    const chosen=fields.filter(([,control])=>control.checked).map(([key])=>key);
    notebook('cross');status('正在核对共同交易日与浪型…');return api().compare(next('compare'),requestSettings(),chosen);
  });
};
$('import').onclick=async()=>{
  try {
    const kind=['tdx','stooq'].includes(state.source)?state.source:'csv';
    const filename=await api().open_file(kind==='tdx'?'tdx':'csv');if(!filename)return;
    if(kind==='tdx'){status('正在导入通达信日线…');await api().import_data(next('import'),kind,filename,state.symbol,'',{});return;}
    const columns=await api().csv_columns(filename);
    const symbol=input('text',state.symbol), name=input('text',state.view?.title||state.symbol);
    const basis=select([['index_raw','指数 · 不复权'],['equity_raw','个股 · 不复权']]);
    const mapping={},fields=kind==='stooq'?[node('div',`${state.symbol} · Stooq 未复权原始文件`)]:
      [field('统一标的编号',symbol),field('标的名称',name),field('行情口径',basis)];
    for(const [key,cn] of Object.entries({date:'日期',open:'开盘',high:'最高',low:'最低',close:'收盘',volume:'成交量（可空）'})) {
      const dropdown=select([['','请选择'],...columns.map(col=>[col,col])]);
      dropdown.value=columns.find(col=>col.toLowerCase()===key||col===cn)||'';mapping[key]=dropdown;fields.push(field(cn,dropdown));
    }
    modal('映射未复权日线 CSV',fields,()=>{
      status('正在导入日线…');return api().import_data(next('import'),kind,filename,symbol.value.trim().toUpperCase(),name.value,
        Object.fromEntries(Object.entries(mapping).map(([k,v])=>[k,v.value])),basis.value);
    });
  } catch(error){status(String(error));}
};
$('adjustImport').onclick=async()=>{
  if(state.adjustSymbol===state.symbol){state.adjustSymbol=null;fit();return;}
  try{const file=await api().open_file('csv');if(file){state.adjustPending=state.symbol;await api().import_adjustment(next('adjustment'),file,state.symbol);}}
  catch(error){status(String(error));}
};
$('followScenario').onchange=()=>{if($('followScenario').checked&&state.view?.engine.some(r=>r.key===state.view.scenario.current)){state.selected=state.view.scenario.current;renderCandidates();renderSelected();}};
$('switchLog').onclick=()=>{
  const box=node('section','','caseHistory');
  for(const s of (state.switches||[]).slice().reverse()){
    const d=node('details');
    d.append(node('summary',s.day+' · '+shortPath(s.current)+' · '+switchNames[s.reason]));
    d.append(node('p','上日 '+(s.previous||'—')),node('p','当日榜首 '+(s.leader||'—')),node('p','动态主案 '+(s.current||'—')),node('p','领先原案 '+fmt(s.gap)+' · 收盘 '+fmt(s.close)));
    box.append(d);
  }
  modal('连续交易日切换记录 · 跳日重新开始',[box],()=>{});
};
$('track').onclick=()=>{
  const row=selected();if(!row)return;
  state.tracked=row.key; state.trackRows=[{date:state.view.as_of.slice(0,10),score:row.score,rank:row.rank,without:row.without_band_rank}];
  status(`正在追踪 ${row.family_label} ${row.wave} · ${row.confirmed_points[0].date}`);renderTimeline();
};
$('playButton').onclick=()=>{if(state.playback){stopPlayback();return;}state.playback=true;$('playButton').textContent='暂停';playNext();};
$('timeline').oninput=()=>{
  cancelTimeline(); const day=state.timeline[Number($('timeline').value)];$('timelineDate').textContent=day||'';
  next('fit');state.fittedId=null;$('seal').disabled=true;
  dragDebounce=setTimeout(()=>seek(day),95);
};
$('line').onclick=()=>{
  if(!selected()){status('请先选择可拟合的浪型。');return;}
  state.drawing=!state.drawing;$('line').classList.toggle('on',state.drawing);$('canvasPane').style.cursor=state.drawing?'crosshair':'';
  status(state.drawing?'点击主图获取外挂边界价格':'');
};
function showInvalidation(event) {
  if(!state.drawing||!event.point)return;
  const row=selected(),value=candle.coordinateToPrice(event.point.y);if(!row||!Number.isFinite(value)||value<=0)return;
  state.drawing=false;$('line').classList.remove('on');$('canvasPane').style.cursor='';
  const price=input('number',value.toFixed(2));price.step='0.01';
  const op=select([['>','上破 >'],['<','下破 <'],['>=','达到或高于 ≥'],['<=','达到或低于 ≤']]);
  op.value=value>=state.view.bars.at(-1).close?'>':'<';
  const basis=select([['extreme','盘中极值'],['close','日线收盘']]);
  const date=input('date',state.view.as_of.slice(0,10));
  modal('注入外挂失效条件',[node('p',`${state.symbol} · ${row.family_label} ${row.wave} · 起点 ${row.confirmed_points[0].date}`),
    field('价格',price),field('比较条件',op),field('验证口径',basis),field('生效日期',date)],()=>{
    if(!Number(price.value)||!date.value)throw new Error('请选择有效价格和日期。');
    state.conditions=[...state.conditions,{symbol:state.symbol,family:row.family,origin:row.confirmed_points[0].date,
      wave:row.wave,known_at:`${date.value}T00:00:00+08:00`,price:Number(price.value),operator:op.value,basis:basis.value,source:'desktop_manual'}];
    editRules();fit();
  });
}
chart.subscribeClick(showInvalidation);
function editRules() {
  const area=$('ruleRows');area.replaceChildren();
  for(const [index,rule] of state.conditions.entries()) {
    const tag=node('div',`${rule.symbol} ${rule.wave} · ${rule.operator} ${fmt(rule.price)} · ${rule.known_at.slice(0,10)} `,'tab-description');
    tag.append(button('移除',()=>{state.conditions.splice(index,1);editRules();fit();}));area.append(tag);
  }
}
const trialFields=['flat_floor','amplitude_knee','enumeration_weight','start_skip'];
$('trialRun').onclick=()=>{
  state.trial={};for(const key of trialFields)if($(key).value!=='')state.trial[key]=Number($(key).value);
  fit();
};
$('trialReset').onclick=()=>{state.trial={};for(const key of trialFields)$(key).value='';fit();};
async function sealSnapshot(){try{await api().save_snapshot(next('seal'),state.fittedId);}catch(error){status(String(error));}}
$('seal').onclick=sealSnapshot;$('trialSeal').onclick=sealSnapshot;

function start() {
  if(state.catalog)return;
  api().catalog().then(catalog=>{state.catalog=catalog;useSymbol(state.symbol);}).catch(error=>status(String(error)));
}
window.addEventListener('pywebviewready',start,{once:true});
if(window.pywebview?.api)start();
