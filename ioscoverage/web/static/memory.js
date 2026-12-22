'use strict';
(() => {
  const $=id=>document.getElementById(id);
  const charts=window.MemoryCharts;
  let selected=null,offset=0,stageOffset=0,listVersion=0,detailVersion=0,busy=false,pending=false,paused=false;
  let latestOverview=null,latestDetail=null,diagnosticPending=false;
  let selectedCycle=null,cycleVersion=0,attemptOffset=0,lastCycleLoaded=0,attemptOptions='';
  let query=new URLSearchParams();
  const rows=new Map();
  const descriptions={
    main:{title:'Main server',description:'Shared HTTP, reports and application memory'},
    host:{title:'Host memory',description:'System memory accounts · shown separately from process totals',host:true},
    collector:{title:'Memory collector',description:'The monitoring process itself'},
    auxiliary:{title:'Auxiliary processes',description:'Verified service descendants · excludes analysis groups'}
  };
  const labels={recording:'Recording',complete:'Complete',degraded:'Partial data',interrupted:'Interrupted',not_collected:'Not collected',disabled:'Disabled',
    success_recomputed:'Completed',success_reused:'Reused',analysis_cancelled:'Cancelled',archived:'Archived'};
  function element(tag,className,value) {
    const node=document.createElement(tag);if(className)node.className=className;if(value!==undefined)node.textContent=value;return node;
  }
  function badge(target,status,label) {
    target.className='badge '+(status==='recording'?'positive live':status==='complete'||status==='success_recomputed'||status==='success_reused'?'positive':status==='degraded'||status==='interrupted'?'warning':'neutral');
    target.textContent=label||labels[status]||status||'Unknown';
  }
  function duration(seconds) {
    if(!Number.isFinite(seconds))return 'Unavailable';
    if(seconds<1)return `${Math.round(seconds*1000)} ms`;
    if(seconds<60)return `${seconds.toFixed(1)} s`;
    return `${Math.floor(seconds/60)}m ${Math.floor(seconds%60)}s`;
  }
  function readable(value) {return labels[value]||String(value||'Unknown').replaceAll('_',' ');}
  function short(value) {return value?value.slice(0,8):'—';}
  function errorMessage(error) {
    if(error.status===401)return 'Your session expired. Sign in again to view monitoring.';
    if(error.status===403)return 'An administrator session is required to view monitoring.';
    return error.message||'Unable to load observations. Please retry.';
  }
  async function get(url,options) {
    const response=await fetch(url,{cache:'no-store',credentials:'same-origin',...options});
    const value=await response.json();
    if(!response.ok) {const error=new Error(value.message||value.error||`HTTP ${response.status}`);error.status=response.status;throw error;}
    return value;
  }
  function drawOverview() {
    if(!latestOverview)return;
    const cutoff=Date.now()/1000-Number($('overview-window').value);
    for(const [name,options] of Object.entries(descriptions)) {
      const curve=latestOverview.curves?.[name]||{};
      charts.render($('chart-'+name),{...curve,points:(curve.points||[]).filter(p=>p.utc>=cutoff)},
        {...options,identity:latestOverview.health?.instance});
    }
  }
  function renderOverview(data) {
    latestOverview=data;
    const health=data.health||{},instance=data.overview,latest=instance?.latest||{},host=latest.host;
    badge($('health-badge'),health.collection||data.collection||'not_collected');
    const updated=health.heartbeat||instance?.updated;
    $('status').textContent=`${updated?'Updated '+charts.stamp(updated,true):'Waiting for first samples'} · ${paused?'Updates paused':'Live updates every 2 seconds'}${health.error?' · '+readable(health.error):''}`;
    $('host-total').textContent=charts.bytes(host?.physical_memory);
    $('host-description').textContent=`Swap used ${charts.bytes(host?.swap?.used)}`;
    $('main-rss').textContent=charts.bytes(latest.main?.rss);
    $('main-footprint').textContent=`Physical footprint ${charts.bytes(latest.main?.footprint)}`;
    $('collector-rss').textContent=charts.bytes(latest.collector?.rss);
    const cpu=latest.collector_cpu_percent_one_core;
    $('collector-cpu').textContent=Number.isFinite(cpu)?`CPU ${cpu.toFixed(2)}% of one core`:'CPU measurement pending';
    $('active-tasks').textContent=latest.main?.overlap_tasks??'—';
    $('active-description').textContent=`${latest.main?.cold_owners??0} report cold reads · single worker`;
    const range=data.range;
    $('range').textContent=range?.earliest_available?`Available from ${charts.stamp(range.earliest_available,true)}`:'No retained samples yet';
    $('storage').textContent=range?`Retained ${charts.bytes(range.retained_bytes)} · written ${charts.bytes(instance?.written_bytes)}${instance?.evicted_bytes?' · evicted '+charts.bytes(instance.evicted_bytes):''}`:'';
    $('overview-summary').textContent=JSON.stringify({health:data.health,overview:data.overview,range:data.range},null,2);
    drawOverview();
  }
  function cellLine(cell,primary,secondary) {
    cell.replaceChildren(element('span','cell-value',primary));
    if(secondary)cell.append(element('span','cell-secondary',secondary));
  }
  function renderCycles(cycles,total) {
    const body=$('tasks'),keep=new Set();
    cycles.forEach((cycle,index)=>{
      keep.add(cycle.id);
      let row=rows.get(cycle.id);
      if(!row) {
        row=element('tr');row.cellsList=Array.from({length:6},()=>element('td'));row.append(...row.cellsList);
        row.taskButton=element('button','task-link');row.taskButton.type='button';row.taskButton.onclick=()=>selectCycle(cycle.id);
        rows.set(cycle.id,row);
      }
      row.className=cycle.id===selectedCycle?'selected':'';
      const cells=row.cellsList,summary=cycle.summary,sampled=(summary?.valid_points||0)>0;
      row.taskButton.textContent=cycle.project||'Unknown project';
      row.taskButton.setAttribute('aria-label',`View Cycle memory for ${cycle.project||'unknown project'}, Cycle ${short(cycle.id)}`);
      cells[0].replaceChildren(row.taskButton,element('span','cell-secondary mono',`Cycle ${short(cycle.id)}`));cells[0].title=cycle.id;
      const archived=cycle.cycle_status==='archived';
      const result=element('span','badge');badge(result,archived?'archived':cycle.active_attempts?'recording':cycle.result||'interrupted',archived?'Archived':cycle.active_attempts?'Analyzing':cycle.result?readable(cycle.result):'Observation interrupted');
      cells[1].replaceChildren(result,element('span','cell-secondary',`${cycle.platform==='ios'?'iOS / LLVM':cycle.platform==='android'?'Android / JaCoCo':cycle.platform||'Unknown'}${archived?'':' · latest execution'}`));
      cellLine(cells[2],charts.bytes(summary?.footprint?.peak_bytes),`RSS ${charts.bytes(summary?.rss?.peak_bytes)}`);
      cellLine(cells[3],sampled?duration(summary.footprint.warning.total_seconds):'Not observed',sampled?`Limit ${duration(summary.footprint.limit.total_seconds)}`:'');
      const quality=element('span','badge');badge(quality,cycle.status);
      cells[4].replaceChildren(element('span','cell-value',duration(cycle.analysis_seconds)),element('span','cell-secondary',`${cycle.attempt_count} executions · ${cycle.round_count} round${cycle.round_count===1?'':'s'}${cycle.unknown_attempts?' · '+cycle.unknown_attempts+' interrupted/unknown':''}`),quality);
      const facts=cycle.facts;
      cellLine(cells[5],facts?.build_count!=null?`${facts.build_count} builds · ${facts.run_count??'—'} runs`:'Size unavailable',`Latest snapshot · ${charts.stamp(cycle.observed_until??cycle.ended,true)}`);
      if(body.children[index]!==row)body.insertBefore(row,body.children[index]||null);
    });
    for(const [id,row] of rows)if(!keep.has(id)){row.remove();rows.delete(id);}
    $('tasks-empty').hidden=cycles.length>0;$('task-count').textContent=`${total} Cycle${total===1?'':'s'}`;
    $('page-label').textContent=`Page ${offset/100+1}`;$('previous').disabled=offset===0;$('next').disabled=offset+cycles.length>=total;
  }
  function renderCycle(value) {
    $('cycle-content').hidden=false;$('execution-details').hidden=false;
    $('cycle-heading').textContent=value.project||'Cycle memory';
    $('cycle-identity').textContent=`Cycle ${value.id} · ${value.attempt_count} executions · ${value.round_count} round${value.round_count===1?'':'s'}`;
    $('cycle-report').href=`/cycles/${encodeURIComponent(value.id)}`;
    badge($('cycle-state'),value.status);
    $('cycle-status').textContent=`${charts.stamp(value.started,true)} — ${charts.stamp(value.observed_until??value.ended,true)} · ${value.active_attempts?'Live analysis observation':value.observation_state==='interrupted'?'Observation interrupted; execution end unknown':'Retained analysis history'}${value.unknown_attempts?' · '+value.unknown_attempts+' interrupted/unknown executions':''} · ${duration(value.analysis_seconds)} in analysis`;
    const s=value.summary,limits=value.thresholds,sampled=(s?.valid_points||0)>0;
    $('cycle-metrics').replaceChildren(
      metric('Cycle sampled RSS peak',charts.bytes(s?.rss?.peak_bytes),'Highest observed execution total'),
      metric('Cycle footprint peak',charts.bytes(s?.footprint?.peak_bytes),'Sequential executions are not added together'),
      metric('Above warning',sampled?duration(s.footprint.warning.total_seconds):'Unavailable',limits?`Footprint > ${charts.bytes(limits.warning_bytes)}`:'Different threshold configurations'),
      metric('Above limit',sampled?duration(s.footprint.limit.total_seconds):'Unavailable',limits?`Footprint > ${charts.bytes(limits.limit_bytes)}`:'Different threshold configurations'));
    charts.render($('cycle-curve'),value.curve,{title:'Cycle analysis memory',description:'Analysis process groups over time · all matching executions in this Cycle',identity:value.id,emptyMessage:'No retained raw samples for this Cycle',limits:limits?[limits.warning_bytes,limits.limit_bytes]:[]});
    $('cycle-quality').textContent=`Valid observed intervals ${duration(s?.valid_seconds)} · Unobserved time within this history ${duration(value.unobserved_seconds)}. Waiting, execution boundaries and missing samples are not filled with zero. Shared main-server memory is shown separately above.${value.overlaps?.length?' Overlapping executions have no synchronized total; those intervals and the overall Cycle peak remain unavailable.':''}${value.raw_points_missing||value.curve.gaps?.length?' Some raw samples are unavailable; retained summaries may cover a larger interval than this curve.':''}`;
    const picker=$('execution-picker');
    const key=JSON.stringify(value.attempts.map(a=>[a.id,a.result,a.generation,a.observation_state]));
    if(key!==attemptOptions) {
      attemptOptions=key;picker.replaceChildren();
      const placeholder=element('option','','Choose an execution to inspect');placeholder.value='';picker.append(placeholder);
      for(const attempt of value.attempts) {
        const option=element('option','',`${charts.stamp(attempt.started,true)} · generation ${attempt.generation??'—'} · ${attempt.result?readable(attempt.result):attempt.observation_state==='recording'?'Live observation':'Observation interrupted'} · ${short(attempt.id)}`);
        option.value=attempt.id;picker.append(option);
      }
      picker.value=selected||'';
    }
    $('execution-count').textContent=`${value.attempt_count} individual executions retained`;
    $('execution-page').textContent=`Page ${attemptOffset/100+1}`;
    $('previous-executions').disabled=attemptOffset===0;$('next-executions').disabled=attemptOffset+value.attempts.length>=value.attempt_count;
  }
  async function loadCycle(force=false) {
    if(!selectedCycle || (!force&&Date.now()-lastCycleLoaded<5000))return;
    const id=selectedCycle,ticket=++cycleVersion,currentOffset=attemptOffset;
    const params=new URLSearchParams(query);params.set('attempt_offset',String(currentOffset));
    try {
      const value=await get(`/api/v1/admin/memory/cycles/${id}?${params}`);
      if(id!==selectedCycle||ticket!==cycleVersion||attemptOffset!==currentOffset)return;
      lastCycleLoaded=Date.now();renderCycle(value);
    } catch(error) {if(id===selectedCycle&&ticket===cycleVersion)$('cycle-status').textContent=errorMessage(error);}
  }
  function selectCycle(id) {
    selectedCycle=id;attemptOffset=0;lastCycleLoaded=0;cycleVersion++;attemptOptions='';selected=null;detailVersion++;latestDetail=null;
    $('cycle-detail').hidden=false;$('cycle-content').hidden=true;$('cycle-heading').textContent='Loading Cycle…';$('cycle-identity').textContent='';$('cycle-state').textContent='';$('cycle-status').textContent='Loading retained executions…';
    $('detail').hidden=true;$('execution-details').open=false;$('execution-details').hidden=true;
    for(const [key,row] of rows)row.className=key===id?'selected':'';
    loadCycle(true);
    $('cycle-detail').scrollIntoView({behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});
  }
  function metric(label,value,description) {
    const card=element('article','metric-card');card.append(element('span','metric-label',label),element('strong','',value),element('span','metric-description',description));return card;
  }
  function renderDetail(detail,curve) {
    latestDetail=detail;
    $('detail-content').hidden=false;
    $('detail').hidden=false;
    $('detail-heading').textContent=detail.project||'Attempt detail';
    $('detail-identity').textContent=`Attempt ${detail.id} · generation ${detail.generation??'—'} · round ${detail.round??'—'}`;
    badge($('detail-state'),detail.status);
    const summary=detail.summary,sampled=(summary?.valid_points||0)>0;
    $('detail-status').textContent=`${detail.result?readable(detail.result):detail.observation_state==='recording'?'Live analysis observation':'Observation interrupted; execution end unknown'} · ${sampled?summary.valid_points+' valid samples':'No valid samples'} · sampled values do not prove a strict memory limit`;
    const limits=detail.thresholds||{warning_bytes:2e9,limit_bytes:2.5e9};
    $('detail-metrics').replaceChildren(
      metric('Sampled RSS peak',charts.bytes(summary?.rss?.peak_bytes),summary?.rss?.peak_at?charts.stamp(summary.rss.peak_at,true):'No observed peak'),
      metric('Physical footprint peak',charts.bytes(summary?.footprint?.peak_bytes),summary?.footprint?.peak_at?charts.stamp(summary.footprint.peak_at,true):'No observed peak'),
      metric('Above warning',sampled?duration(summary.footprint.warning.total_seconds):'Unavailable',`Footprint > ${charts.bytes(limits.warning_bytes)}`),
      metric('Above limit',sampled?duration(summary.footprint.limit.total_seconds):'Unavailable',`Footprint > ${charts.bytes(limits.limit_bytes)}`));
    charts.render($('task-curve'),curve,{title:'Analysis process group',description:'RSS and footprint · same-round member totals',identity:detail.id,limits:[limits.warning_bytes,limits.limit_bytes],stages:detail.stages});
    charts.render($('main-curve'),curve.main_context,{title:'Shared main process',description:'30 seconds before and after this attempt · not per-request allocation',identity:detail.id});
    const validSeconds=summary?.valid_seconds;
    const gapParts=[`Valid coverage ${duration(validSeconds)}`,`Unknown intervals ${duration(summary?.unknown_seconds)}`];
    if(detail.start_blind_seconds!=null)gapParts.push(`First-sample delay ${duration(detail.start_blind_seconds)}`);
    if(detail.exit_blind_seconds!=null)gapParts.push(`Exit blind spot ${duration(detail.exit_blind_seconds)}`);
    if(curve.gaps?.length)gapParts.push(`${curve.gaps.length} retention or read gaps`);
    gapParts.push('Short processes and peaks between samples may be missed.');
    $('gaps').textContent=gapParts.join(' · ');
    const stages=$('stages');stages.replaceChildren();
    for(const stage of detail.stages||[]) {
      const row=element('tr');
      [readable(stage.label),charts.stamp(stage.started),duration((stage.ended||Date.now()/1000)-stage.started),charts.bytes(stage.summary?.footprint?.peak_bytes)].forEach(value=>row.append(element('td','',value)));
      const cell=element('td'),state=element('span','badge');badge(state,stage.status);cell.append(state);row.append(cell);stages.append(row);
    }
    $('stage-page').textContent=`Page ${stageOffset/100+1}`;
    $('stage-empty').textContent=detail.stages?.length?'':'No stages in this page';
    $('previous-stages').disabled=stageOffset===0;$('more-stages').disabled=(detail.stages?.length||0)<100;
    const exports=$('exports');exports.replaceChildren();
    for(const format of ['json','csv','html']) {
      const link=element('a','',`Download ${format.toUpperCase()}`);link.href=`/api/v1/admin/memory/tasks/${detail.id}/export?format=${format}`;link.download='';exports.append(link);
    }
    $('diagnostic-submit').disabled=detail.observation_state!=='recording'||diagnosticPending;
    $('diagnostic-submit').textContent=diagnosticPending?'Requesting…':'Start diagnostic';
    $('diagnostic-state').textContent=detail.diagnostic?`250 ms active until ${charts.stamp(detail.diagnostic.expires,true)}`:
      detail.observation_state!=='recording'?'Available only for a live observed execution.':detail.diagnostic_history?.length?'Previous diagnostic expired. Normal sampling restored.':'1–900 seconds. Does not start or repeat analysis.';
    $('summary').textContent=JSON.stringify({...detail,overlapping_activities:curve.activities,display_gaps:curve.gaps},null,2);
  }
  async function loadDetail() {
    if(!selected||!$('execution-details').open)return;
    const id=selected,ticket=++detailVersion,currentStage=stageOffset;
    try {
      const [detail,curve]=await Promise.all([
        get(`/api/v1/admin/memory/tasks/${id}?stage_offset=${currentStage}`),get(`/api/v1/admin/memory/tasks/${id}/curve`)
      ]);
      if(ticket!==detailVersion||id!==selected||stageOffset!==currentStage)return;
      renderDetail(detail,curve);
    } catch(error) {if(ticket===detailVersion&&id===selected)$('detail-status').textContent=errorMessage(error);}
  }
  function selectTask(id) {
    selected=id;stageOffset=0;detailVersion++;latestDetail=null;
    $('detail-content').hidden=true;$('detail-identity').textContent='';$('detail-state').textContent='';
    $('detail').hidden=false;$('detail-heading').textContent='Loading attempt…';$('detail-status').textContent='Loading observations…';
    for(const [key,row] of rows)row.className=key===id?'selected':'';
    loadDetail();
    $('detail').scrollIntoView({behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});
  }
  async function refresh(force=false) {
    if(document.hidden && !force)return;
    if(paused && !force)return;
    if(busy) {if(force)pending=true;return;}
    busy=true;const ticket=++listVersion;
    try {
      const params=new URLSearchParams(query);params.set('offset',String(offset));params.set('view','cycles');
      const data=await get('/api/v1/admin/memory?'+params);
      if(ticket!==listVersion)return;
      $('page-error').hidden=true;
      renderOverview(data);renderCycles(data.cycles||[],data.total||0);
      await loadCycle(force);
      await loadDetail();
    } catch(error) {
      if(ticket!==listVersion)return;
      $('page-error').textContent=errorMessage(error);$('page-error').hidden=false;
    } finally {
      busy=false;if(pending){pending=false;refresh(true);}
    }
  }
  function changeList() {listVersion++;refresh(true);}
  $('filters').onsubmit=event=>{
    event.preventDefault();query=new URLSearchParams();
    for(const [key,value] of new FormData(event.target))if(value)query.set(key,key==='since'||key==='until'?String(new Date(value).getTime()/1000):value);
    offset=0;selectedCycle=null;selected=null;cycleVersion++;detailVersion++;$('cycle-detail').hidden=true;changeList();
  };
  $('previous').onclick=()=>{offset=Math.max(0,offset-100);changeList();};$('next').onclick=()=>{offset+=100;changeList();};
  $('previous-stages').onclick=()=>{stageOffset=Math.max(0,stageOffset-100);loadDetail();};$('more-stages').onclick=()=>{stageOffset+=100;loadDetail();};
  $('refresh').onclick=()=>refresh(true);
  $('pause').onclick=()=>{paused=!paused;$('pause').textContent=paused?'Resume updates':'Pause updates';if(paused)$('status').textContent='Updates paused · select Refresh to update once';else refresh(true);};
  $('overview-window').onchange=drawOverview;
  $('execution-picker').onchange=event=>{if(event.target.value)selectTask(event.target.value);else{selected=null;detailVersion++;$('detail').hidden=true;}};
  function changeExecutionPage(delta){attemptOffset=Math.max(0,attemptOffset+delta);selected=null;detailVersion++;$('detail').hidden=true;loadCycle(true);}
  $('previous-executions').onclick=()=>changeExecutionPage(-100);$('next-executions').onclick=()=>changeExecutionPage(100);
  $('diagnostic').onsubmit=async event=>{
    event.preventDefault();if(!selected||diagnosticPending)return;
    const id=selected;diagnosticPending=true;$('diagnostic-submit').disabled=true;$('diagnostic-submit').textContent='Requesting…';
    try {
      await get(`/api/v1/admin/memory/tasks/${id}/diagnostic`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seconds:Number(new FormData(event.target).get('seconds'))})});
      if(selected===id){$('diagnostic-state').textContent='Diagnostic requested. Waiting for collector confirmation.';await loadDetail();}
    } catch(error) {if(selected===id)$('diagnostic-state').textContent=errorMessage(error);}
    finally {diagnosticPending=false;$('diagnostic-submit').textContent='Start diagnostic';$('diagnostic-submit').disabled=latestDetail?.observation_state!=='recording';}
  };
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!paused)refresh();});
  setInterval(()=>refresh(),2000);refresh();
})();
