'use strict';

const $ = selector => document.querySelector(selector);
const icons = {
  chat: 'M21 11a9 8 0 0 1-9 8 10 10 0 0 1-4-.8L3 20l1.3-4.3A8 8 0 0 1 3 11a9 8 0 1 1 18 0ZM8 10h8m-8 3h5',
  flow: 'M3 4h6v5H3zM15 15h6v5h-6zM3 15h6v5H3zM6 9v6m0-3h12v3',
  database: 'M3 6a9 3.5 0 1 0 18 0 9 3.5 0 1 0-18 0Zm0 0v12a9 3.5 0 0 0 18 0V6M3 12a9 3.5 0 0 0 18 0',
  secure: 'M12 2 3.5 5.5V11c0 5 3 8.8 8.5 11 5.5-2.2 8.5-6 8.5-11V5.5ZM8 12l3 3 5-6',
  scan: 'M3 8V5q0-2 2-2h3m8 0h3q2 0 2 2v3m0 8v3q0 2-2 2h-3M8 21H5q-2 0-2-2v-3M8 12a4 4 0 1 0 8 0 4 4 0 1 0-8 0Z',
  back: 'M15 5 8 12l7 7', forward: 'm9 5 7 7-7 7', arrow: 'M4 12h16m-7-7 7 7-7 7',
  reset: 'M3 11a9 9 0 1 1 2 7M3 4v7h7', play: 'M6 4v16l14-8Z', pause: 'M7 5h3v14H7zm8 0h3v14h-3z',
  plus: 'M4 12h16M12 4v16', minus: 'M4 12h16', close: 'M5 5l14 14m0-14L5 19',
  fit: 'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6',
  code: 'm7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
  external: 'M13 4h7v7M20 4 10 14m0-10H5q-1 0-1 1v14q0 1 1 1h14q1 0 1-1v-5',
  intake: 'M5 3h11l3 3v15H5zM9 8h4m-4 4h6m-6 4h6',
  worklist: 'm3 6 1.6 1.6L7 4m3 2h11M3 12l1.6 1.6L7 10m3 2h11M3 18l1.6 1.6L7 16m3 2h11',
  grounding: 'M3 10a7 7 0 1 0 14 0 7 7 0 0 0-14 0Zm12 5 6 6',
  preview: 'M2 12C6 2 18 2 22 12 18 22 6 22 2 12ZM9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0Z',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2',
  handoff: 'M12 3 1.6 21h20.8ZM12 9v5m0 3v.4',
  check: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0Zm5 0 3 3 5-6',
  reject: 'M12 2 3 6v5q0 7 9 11 9-4 9-11V6ZM9 9l6 6m0-6-6 6',
  clock: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0Zm9-5v5l3 2',
  dependency: 'M3 6h3c5 0 7 12 12 12h3m-4-4 4 4-4 4M3 18h3c1.5 0 3-1.5 4-3M14 9c1-1.5 2.5-3 4-3h3m-4-4 4 4-4 4',
  revision: 'M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zm10-10 4 4M13 21h8',
  multi: 'M12 2 2 7l10 5 10-5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  input: 'M14 4h6v16h-6M3 12h12m-5-5 5 5-5 5',
  output: 'M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5',
  github: 'M12 .8a11.5 11.5 0 0 0-3.64 22.4c.58.1.79-.25.79-.56v-2.16c-3.2.7-3.88-1.36-3.88-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.04-.71.08-.7.08-.7 1.16.09 1.77 1.19 1.77 1.19 1.03 1.76 2.7 1.25 3.36.96.1-.75.4-1.26.73-1.55-2.55-.29-5.24-1.28-5.24-5.69 0-1.26.45-2.29 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.17 1.18a11 11 0 0 1 5.76 0c2.2-1.49 3.16-1.18 3.16-1.18.64 1.59.24 2.76.12 3.05a4.46 4.46 0 0 1 1.18 3.09c0 4.42-2.69 5.39-5.25 5.68.41.36.78 1.06.78 2.14v3.17c0 .31.21.67.8.56A11.5 11.5 0 0 0 12 .8Z'
};

function el(name, cls, value) {
  const tag = document.createElement(name);
  if (cls) tag.className = cls;
  if (value != null) tag.textContent = value;
  return tag;
}
function svg(name, attrs, value) {
  const shape = document.createElementNS('http://www.w3.org/2000/svg',name);
  for (const [k,v] of Object.entries(attrs)) shape.setAttribute(k,v);
  if (value != null) shape.textContent = value;
  return shape;
}
function icon(name) {
  const s = svg('svg',{viewBox:'0 0 24 24',class:'icon','aria-hidden':true});
  const fill = ['github','play','pause'].includes(name);
  s.append(svg('path',{d:icons[name],...(fill ? {fill:'currentColor',stroke:'none'} : {})}));
  return s;
}
function labeled(button, glyph, text) {
  button.replaceChildren(icon(glyph),document.createTextNode(text));
  return button;
}

const nodes = {
  intake: ['Intake','Intake & Planner','intake',24,30],
  worklist: ['Worklist','Worklist Scheduler','worklist',232,30],
  grounding: ['Grounding','Grounding Read-Only','grounding',440,30],
  preview: ['Preview','Preview Simulator','preview',440,210],
  consent: ['Consent','Consent Gate','secure',232,210],
  commit: ['Commit','Commit & Ledger','database',24,210],
  handoff: ['Handoff','Reject / Handoff','handoff',232,374]
};
const stateName = {passed:'已通过',active:'激活',blocked:'已拦截',locked:'已锁定',idle:'未触发',waiting:'等确认'};
const links = {
  'intake->worklist': 'M200 92 H228',
  'worklist->grounding': 'M408 92 H436',
  'grounding->preview': 'M528 154 V206',
  'preview->consent': 'M440 272 H412',
  'consent->commit': 'M232 272 H204',
  'consent->handoff': 'M320 334 V370',
  'intake->handoff': 'M55 154 V166 Q55 179 42 179 H22 Q10 179 10 191 V411 Q10 424 23 424 H228',
  'intake->consent': 'M112 154 V170 Q112 182 124 182 H308 Q320 182 320 194 V206',
  'intake->grounding': 'M112 30 V25 Q112 10 127 10 H513 Q528 10 528 25 V26'
};
const statusIcons = {passed:'check',blocked:'reject',locked:'lock',waiting:'clock'};
const scenarios = [];
let scene, turn, selected, timer, zoom=1, offset={x:0,y:0};
const visibleState = n => n.status==='idle' && n.badge_text==='Waiting' ? 'waiting' : n.status;
const currentNode = id => turn.nodes.find(n=>n.id===id);
const isMobile = () => matchMedia('(max-width:990px),(max-height:659px)').matches;

function drawGraph() {
  const root = $('#topology');
  const defs = svg('defs',{});
  for (const [id,color] of [['normal','#bdc9d9'],['path','#2563eb']]) {
    const arrow=svg('marker',{id,markerHeight:10,markerWidth:10,refX:9,refY:5,orient:'auto',markerUnits:'userSpaceOnUse'});
    arrow.append(svg('path',{d:'M0 0 L10 5 L0 10 Z',fill:color}));
    defs.append(arrow);
  }
  root.replaceChildren(defs);
  for (const [id,d] of Object.entries(links)) {
    const flowing=turn.active_edges.includes(id);
    if (id.startsWith('intake->') && ['consent','grounding'].includes(id.split('->')[1]) && !flowing) continue;
    const cls='edge'+(id.endsWith('handoff')?' branch':'')+(flowing?' flowing':'');
    root.append(svg('path',{d,class:cls,'data-edge':id,'marker-end':'url(#'+(flowing?'path':'normal')+')'}));
  }
  for (const n of turn.nodes) {
    const [title,full,glyph,x,y]=nodes[n.id], state=visibleState(n);
    const h=n.id==='handoff'?99:124;
    const group=svg('g',{class:'node '+state,transform:'translate('+x+' '+y+')','data-node':n.id,'data-status':n.status,
      role:'button',tabindex:0,'aria-label':full+' · '+stateName[state]+' · '+n.short_text});
    group.append(svg('title',{},full+' · '+n.summary),
      svg('rect',{x:-4,y:-4,width:184,height:h+8,rx:17,class:'halo'}),
      svg('rect',{width:176,height:h,rx:13,class:'card'}));
    const symbol=icon(glyph);
    const top=h===99?23:29;
    for (const [k,v] of Object.entries({x:13,y:top-11,width:22,height:22,class:'icon glyph'})) symbol.setAttribute(k,v);
    const label=n.id==='handoff' && n.status==='blocked' ? 'Reject' : title;
    group.append(symbol,svg('text',{x:41,y:top+6,class:'name'},label));
    if (statusIcons[state]) {
      const sign=icon(statusIcons[state]);
      for (const [k,v] of Object.entries({x:146,y:top-9,width:19,height:19,class:'icon status-icon'})) sign.setAttribute(k,v);
      group.append(sign);
    } else if (state==='active') {
      group.append(svg('circle',{cx:156,cy:top,r:8,fill:'#d3e4ff'}),svg('circle',{cx:156,cy:top,r:4.5,fill:'#2563eb'}));
    }
    const len=Math.min(148, n.badge_text.length*9.4+19);
    group.append(svg('text',{x:14,y:h===99?53:65,class:'caption'},n.short_text),
      svg('rect',{x:13,y:h-36,width:len,height:24,rx:6,class:'tag-back'}),
      svg('text',{x:22,y:h-19,class:'tag'},n.badge_text));
    if (n.id==='preview'||n.id==='commit') {
      group.append(svg('text',{x:162,y:h-19,'text-anchor':'end',class:'phase'},
        n.id==='preview'?'阶段 1':'阶段 2'));
    }
    group.onclick=()=>{stop(); selectNode(n.id);};
    group.onkeydown=e=>{ if (e.key==='Enter'||e.key===' ') {e.preventDefault(); group.onclick();} };
    root.append(group);
  }
  applyZoom();
}

function applyZoom() {
  const chart=$('#topology'), w=640/zoom, h=480/zoom;
  const limit=(p,max)=>Math.min(Math.max(p,-max),max);
  offset.x=limit(offset.x,Math.max(0,320-w/2));
  offset.y=limit(offset.y,Math.max(0,240-h/2));
  chart.setAttribute('viewBox',[320-w/2+offset.x,240-h/2+offset.y,w,h].join(' '));
  chart.classList.toggle('zoomed',zoom>1);
  $('#scale').textContent=Math.round(zoom*100)+'%';
  $('#minus').disabled=zoom<=.75;
  $('#plus').disabled=zoom>=2;
}
function zoomControls() {
  const chart=$('#topology');
  $('#minus').onclick=()=>{zoom-=.25;applyZoom();};
  $('#plus').onclick=()=>{zoom+=.25;applyZoom();};
  $('#scale').onclick=$('#fit').onclick=()=>{zoom=1;applyZoom();};
  let last;
  chart.onpointerdown=e=>{
    if (zoom<=1 || e.button!==0) return;
    last={x:e.clientX,y:e.clientY};
  };
  chart.onpointermove=e=>{
    if (!last || !e.buttons) return;
    const scale=chart.getScreenCTM().a, dx=e.clientX-last.x, dy=e.clientY-last.y;
    if (!chart.hasPointerCapture(e.pointerId) && Math.hypot(dx,dy)<4) return;
    chart.setPointerCapture(e.pointerId);
    chart.classList.add('dragging');
    offset.x-=dx/scale;
    offset.y-=dy/scale;
    last={x:e.clientX,y:e.clientY};
    applyZoom();
  };
  chart.onpointerup=chart.onpointercancel=chart.onpointerleave=()=>{
    last=null;
    chart.classList.remove('dragging');
  };
}

function showDialog(title,...blocks) {
  stop();
  $('#dialog-title').textContent=title;
  $('#dialog-body').replaceChildren(...blocks);
  $('dialog').showModal();
}
function showSource() {
  const [file,test]=scene.source.split('::');
  const source=el('a','mono',scene.source);
  source.href='https://github.com/soccergreat627-sys/cartpact/blob/v1.0.0/'+file;
  source.target='_blank';
  source.rel='noopener';
  source.title=test;
  const data=el('a','','traces.json');
  data.href='traces.json'; data.target='_blank'; data.rel='noopener';
  showDialog('轨迹来源 · '+scene.title,
    el('h3','','离线回归用例'),source,
    el('h3','','回放口径'),el('p','','使用固定的模型回复运行 Semantic 服务和隔离的 SQLite 商店。对话气泡为中文摘要，可逐轮打开原文。七个节点归纳交易阶段，连接线表示本轮的业务路径。'),
    el('h3','','如何核对写入'),el('p','','DB Writes 只统计本轮提交的业务操作。预览也会记录待确认状态，但不会改写订单。操作号按剧本映射为稳定别名，同一操作在预览和回执中使用同一别名。'),
    el('h3','','静态数据'),data);
}
function makeTranscript() {
  const strip=$('#turns'), progress=$('#progress');
  strip.replaceChildren(); progress.replaceChildren();
  for (const t of scene.turns) {
    const number=t.turn_index;
    const step=el('button');
    step.setAttribute('aria-label','第 '+number+' 轮');
    step.onclick=()=>jump(number);
    progress.append(step);
    const box=el('article','turn'), card=el('button','turn-main');
    const row=el('span','turn-head');
    const style=t.route_label==='Clarify'?'waiting':visibleState(t.nodes.find(n=>n.id===t.focus_node));
    row.append(el('span','turn-number','第 '+number+' 轮'),el('span','label '+style,t.route_label));
    const user=el('span','bubble customer',t.user_summary);
    const agent=el('span','bubble assistant',t.assistant_summary);
    user.prepend(el('span','sr-only','用户 '));
    agent.prepend(el('span','sr-only','CartPact '));
    card.append(row,user,agent);
    card.onclick=()=>jump(number);
    const original=labeled(el('button','original'),'code','对话原文');
    original.onclick=()=>showDialog('第 '+number+' 轮 · 对话原文',el('h3','','用户'),el('p','',t.user_message),
      el('h3','','CartPact'),el('p','',t.assistant_message));
    box.append(card,original);
    strip.append(box);
  }
}

function trackTurn() {
  const strip=$('#turns'), target=strip.children[turn.turn_index-1];
  const box=target.getBoundingClientRect(), frame=strip.getBoundingClientRect();
  if (isMobile()) {
    strip.scrollLeft+=box.left-frame.left+(box.width-frame.width)/2;
  } else if (box.bottom>frame.bottom || box.top<frame.top) {
    strip.scrollTop+=box.top-frame.top-10;
  }
}

const readable = value => {
  if (value===null || value==='') return '—';
  if (typeof value==='boolean') return value?'是':'否';
  if (Array.isArray(value)) return value.map(readable).join('、') || '—';
  if (typeof value==='object') return Object.entries(value).map(([k,v])=>k+' · '+readable(v)).join('，');
  return String(value);
};
function rawData(title,obj) {
  const details=el('details','raw');
  details.append(el('summary','',title),el('pre','',JSON.stringify(obj,null,2)));
  return details;
}
function section(title,cn,glyph,obj) {
  const card=el('section','group'+(glyph==='secure'?' decision':''));
  const h=labeled(el('h3'),glyph,title);
  h.append(el('small','',cn));
  card.append(h);
  const list=el('dl');
  for (const [key,value] of Object.entries(obj)) {
    const pair=el('div'), text=readable(value);
    const plain=/^(OP-\d+|#W\d+|[a-z_]+)$/.test(text);
    pair.append(el('dt','',key),el('dd',plain?'mono':'',text));
    list.append(pair);
  }
  card.append(list.childElementCount ? list : el('p','empty','本轮无记录'));
  return card;
}
function changeTab(db) {
  const batch=[['node-tab','inspect',!db],['db-tab','store',db]];
  for (const [id,panel,show] of batch) {
    const tab=document.getElementById(id);
    tab.setAttribute('aria-selected',String(show));
    document.getElementById(panel).hidden=!show;
  }
}
function selectNode(id,open=true) {
  selected=id;
  const n=currentNode(id), [,title,glyph]=nodes[id], state=visibleState(n);
  for (const node of document.querySelectorAll('.node')) {
    const match=node.dataset.node===selected;
    node.classList.toggle('selected',match);
    node.setAttribute('aria-pressed',String(match));
  }
  const intro=el('div','node-heading '+state);
  const symbol=el('span','node-symbol');
  symbol.append(icon(glyph));
  intro.append(symbol,el('h3','',title),el('span','label',stateName[state]));
  const inspect=$('#inspect');
  inspect.replaceChildren(intro,el('p','conclusion',n.summary),
    section('Input','输入','input',n.input),
    section('Decision / Guardrail','决策与校验','secure',n.decision),
    section('Output','输出','output',n.output),rawData('查看节点 JSON',n));
  if (open) changeTab(false);
  inspect.scrollTop=0;
}
const actionLabels={modify_address:'改收货地址',modify_items:'改商品',cancel:'取消订单',
  modify_user_address:'改默认地址',modify_payment:'改支付方式'};
const ledgerState={consumed:['passed','已提交'],cancelled:['blocked','已失效'],displayed:['waiting','待确认']};
function ledgerTable(ledger) {
  const table=el('table','audit-table');
  const head=table.createTHead().insertRow();
  for(const label of ['OP-ID','Action','Order','Status']) head.append(el('th','',label));
  const body=table.createTBody();
  for (const item of ledger) {
    const row=body.insertRow();
    const [tone,label]=ledgerState[item.status]||['idle',item.status];
    row.append(el('td','mono',item.op_id),el('td','',actionLabels[item.action]||item.action),
      el('td',item.order_id?'mono':'',item.order_id||'账户默认地址'));
    const state=row.insertCell();
    state.append(el('span','label '+tone,label));
    state.title=item.receipt||item.status;
  }
  return table;
}
function renderDB() {
  const pane=$('#store'), n=turn.db_writes_count;
  const mode=n?' (Committed & Audited)':turn.route_label==='Blocked'?' (Blocked)':' (Read-Only)';
  const banner=labeled(el('div','banner '+(n?'passed':'idle')),n?'check':'lock','DB Writes: '+n+mode);
  const heading=el('h3','block-title','订单与账户变更');
  heading.append(el('small','',turn.db_diff.length+' 个字段'));
  pane.replaceChildren(banner,heading);
  if(!turn.db_diff.length) pane.append(el('p','empty','该轮没有变更订单或账户字段。'));
  const diffs=new Map();
  for(const item of turn.db_diff) {
    const order=item.order_id||'账户默认地址';
    if(!diffs.has(order)) {
      const block=el('div','diff');
      block.append(el('strong','',order));
      diffs.set(order,block);
      pane.append(block);
    }
    const row=el('div','diff-row');
    row.append(el('span','',item.field),el('del','',readable(item.before)),icon('arrow'),el('ins','',readable(item.after)));
    diffs.get(order).append(row);
  }
  const ledger=turn.ledger;
  const head=el('h3','block-title','Audit Ledger · 操作账本');
  head.append(el('small','',ledger.filter(x=>x.receipt).length+' 笔回执'));
  pane.append(head);
  if(ledger.length) {
    pane.append(ledgerTable(ledger));
    for(const item of ledger.filter(x=>x.receipt)) {
      pane.append(el('p','receipt mono',item.op_id+'  ✓  '+item.receipt));
    }
  } else pane.append(el('p','empty','尚未生成操作号。'));
  pane.append(rawData('查看账本 JSON',ledger));
  pane.scrollTop=0;
}

// Keep the receipt for the old operation distinct from a new preview on the same turn.
function resultLine() {
  const prior=scene.turns[turn.turn_index-2]?.ledger || [];
  const changes=turn.ledger.filter(entry=>
    !prior.some(old=>old.op_id===entry.op_id && old.status===entry.status));
  if (!changes.length) return currentNode(turn.focus_node).summary;
  const chain=changes.map(e=>e.op_id+' '+ledgerState[e.status][1]).join(' · ');
  return chain+'  /  本轮写入 '+turn.db_writes_count+' 笔';
}

function render(number) {
  turn=scene.turns[number-1];
  const last=number===scene.turns.length;
  if(last) stop();
  $('#prev').disabled=number===1;
  $('#next').disabled=last;
  $('#counter').replaceChildren('Turn ',el('b','',number),' / '+scene.turns.length);
  $('#write-count b').textContent=turn.db_writes_count;
  $('#write-count').classList.toggle('written',turn.db_writes_count>0);
  const violations=turn.unauthorized_count;
  $('#unauthorized b').textContent=violations;
  $('#unauthorized').classList.toggle('violation',violations>0);
  Array.from($('#turns').children).forEach((box,i)=>{
    const current=i===number-1, step=$('#progress').children[i];
    box.classList.toggle('current',current);
    box.firstChild.setAttribute('aria-pressed',String(current));
    if(current) step.setAttribute('aria-current','step');
    else step.removeAttribute('aria-current');
    step.classList.toggle('done',i<number-1);
  });
  trackTurn();
  const focus=currentNode(turn.focus_node);
  drawGraph();
  renderDB();
  selectNode(focus.id,false);
  const label=turn.route_label;
  $('.outcome').className='outcome '+visibleState(focus);
  $('#result-icon').replaceChildren(icon(nodes[focus.id][2]));
  $('#result-label').textContent=focus.short_text+' · '+focus.badge_text;
  $('#result-text').textContent=resultLine();
  $('#announce').textContent=scene.title+'，第 '+number+' 轮，'+label+'。'+focus.summary;
}
function jump(number) {
  stop();
  if (number>=1 && number<=scene.turns.length) render(number);
}
function stop() {
  clearInterval(timer);
  timer=null;
  labeled($('#auto'),'play','自动播放').setAttribute('aria-pressed','false');
}
function togglePlay() {
  if(timer) return stop();
  if(turn.turn_index===scene.turns.length) render(1);
  labeled($('#auto'),'pause','暂停').setAttribute('aria-pressed','true');
  timer=setInterval(()=>render(turn.turn_index+1),3400);
}
function choose(s) {
  stop();
  scene=s;
  zoom=1;offset={x:0,y:0};
  for(const btn of $('#scenarios').children) btn.setAttribute('aria-pressed',String(btn.dataset.id===s.id));
  $('#scene-id').textContent='CASE '+String(scenarios.indexOf(s)+1).padStart(2,'0');
  $('#scene-title').textContent=s.title;
  $('#summary').textContent=s.summary;
  makeTranscript();
  changeTab(false);
  render(s.start_turn);
}
function bind() {
  for (const elem of document.querySelectorAll('[data-icon]')) elem.prepend(icon(elem.dataset.icon));
  for(const s of scenarios) {
    const button=labeled(el('button'),s.id==='mixed'?'secure':s.id,s.title);
    button.dataset.id=s.id;
    button.title=s.summary;
    button.onclick=()=>{
      history.replaceState(null,'','#'+s.id);
      choose(s);
    };
    $('#scenarios').append(button);
  }
  $('#auto').onclick=togglePlay;
  $('#next').onclick=()=>jump(turn.turn_index+1);
  $('#prev').onclick=()=>jump(turn.turn_index-1);
  $('#reset').onclick=()=>{zoom=1; changeTab(false); jump(1);};
  $('#node-tab').onclick=()=>changeTab(false);
  $('#db-tab').onclick=()=>changeTab(true);
  $('#write-count').onclick=$('#outcome-link').onclick=()=>{
    changeTab(true);
    if(isMobile()) $('.details').scrollIntoView({block:'start'});
  };
  $('#source').onclick=showSource;
  $('#close').onclick=()=>$('dialog').close();
  $('dialog').onclick=e=>{if(e.target===e.currentTarget) e.currentTarget.close();};
  document.addEventListener('keydown',e=>{
    if ($('dialog').open || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key==='ArrowLeft'||e.key==='ArrowRight') {
      e.preventDefault();
      jump(turn.turn_index+(e.key==='ArrowLeft'?-1:1));
    }
  });
  let scrollTask;
  $('#turns').onscroll=()=>{
    clearTimeout(scrollTask);
    if(!isMobile()) return;
    scrollTask=setTimeout(()=>{
      const strip=$('#turns');
      const mid=strip.getBoundingClientRect().left+strip.clientWidth/2;
      const idx=[...strip.children].findIndex(a=>{
        const r=a.getBoundingClientRect();
        return r.left<=mid && r.right>=mid;
      });
      if(idx>=0 && idx!==turn.turn_index-1) jump(idx+1);
    },180);
  };
  document.addEventListener('visibilitychange',()=>{if(document.hidden) stop();});
  window.addEventListener('resize',trackTurn);
  zoomControls();
}

async function loadWorkbench() {
  try {
    const response=await fetch('traces.json');
    if(!response.ok) throw Error('HTTP '+response.status);
    const data=await response.json();
    scenarios.push(...data.scenarios);
    const route=()=>{
      if (/^#case-(cents|native|iteration|first)-\d+$/.test(location.hash)) {
        location.replace('history.html' + location.hash);
        return;
      }
      choose(scenarios.find(s=>s.id===location.hash.slice(1))||scenarios[0]);
    };
    bind();
    $('#notice').hidden=true;
    $('main').hidden=$('footer').hidden=false;
    route();
    window.addEventListener('hashchange',route);
  } catch(error) {
    $('main').hidden=$('footer').hidden=true;
    $('#notice').hidden=false;
    $('#notice').textContent='无法加载离线轨迹。请从项目根目录执行 python -m http.server 8080 --directory docs 后打开 http://localhost:8080/ 。';
    console.error(error);
  }
}

loadWorkbench();
