'use strict';
/* SVG charts share one display model; no interpolation across collector gaps. */
window.MemoryCharts = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const views = new WeakMap();
  const processMetrics = [
    {key:'rss', label:'RSS', color:'#2563eb'},
    {key:'footprint', label:'Physical footprint', color:'#0d9488'}
  ];
  const hostMetrics = [
    {key:'wired_bytes', label:'Wired', color:'#2563eb'},
    {key:'compressor_bytes', label:'Compressed', color:'#8b5cf6'},
    {key:'swap_used_bytes', label:'Swap used', color:'#d97706'}
  ];
  const valid = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
  function bytes(value) {
    if (!valid(value)) return 'Unavailable';
    const unit = value >= 1e9 ? 1e9 : value >= 1e6 ? 1e6 : value >= 1e3 ? 1e3 : 1;
    const suffix = unit === 1e9 ? 'GB' : unit === 1e6 ? 'MB' : unit === 1e3 ? 'KB' : 'B';
    return `${(value/unit).toLocaleString('en-US',{maximumFractionDigits:unit===1?0:2})} ${suffix}`;
  }
  function stamp(utc, full=false) {
    return new Date(utc*1000).toLocaleString('en-US', full ?
      {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false} :
      {hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  }
  function niceStep(value) {
    const power = 10**Math.floor(Math.log10(Math.max(value,1e-6)));
    return [1,2,2.5,5,10].find(n => n*power >= value)*power;
  }
  function model(curve, options={}, width=900) {
    const metrics = options.host ? hostMetrics : processMetrics;
    const points = (curve?.points || []).filter(p=>Number.isFinite(p.utc)).slice().sort((a,b)=>a.utc-b.utc);
    const left = width < 500 ? 58 : 70, right = 22, top = 24, bottom = 56, height = 280;
    const from = points.length ? points[0].utc : 0;
    const to = points.length ? points[points.length-1].utc : 1;
    const limits = (options.limits || []).filter(valid);
    const observedMax = Math.max(0, ...points.flatMap(p => p.complete ? metrics.map(m=>valid(p[m.key])?p[m.key]:0) : []));
    const rangeMax = Math.max(observedMax, options.includeLimits ? Math.max(0,...limits) : 0, 1e6);
    const unit = rangeMax >= 1e9 ? 1e9 : 1e6;
    const unitName = unit===1e9?'GB':'MB';
    const step = niceStep(rangeMax/unit*1.08/4);
    const maximum = Math.ceil(rangeMax/unit*1.08/step)*step*unit;
    const x = utc => left+(to === from ? .5 : (utc-from)/(to-from))*(width-left-right);
    const y = value => top+(1-value/maximum)*(height-top-bottom);
    const yTicks = Array.from({length:Math.round(maximum/unit/step)+1},(_,i)=>({value:i*step*unit,y:y(i*step*unit),label:(i*step).toLocaleString('en-US',{maximumFractionDigits:2})}));
    const tickCount = Math.max(2,Math.min(6,Math.floor((width-left-right)/125)));
    const xTicks = !points.length ? [] : to===from ? [{utc:from,x:x(from),label:stamp(from)}] : Array.from({length:tickCount},(_,i)=>{
      const utc=from+(to-from)*i/(tickCount-1);return {utc,x:x(utc),label:stamp(utc)};
    });
    const gaps=[];
    let previous=null;
    const samples=points.filter(p=>p.complete && metrics.some(m=>valid(p[m.key])));
    for (const point of points) {
      if (previous && (!point.complete || !previous.complete || point.display_run!==previous.display_run)) {
        gaps.push({from:previous.utc,to:point.utc});
      }
      previous=point;
    }
    const series=metrics.map(metric=>{
      const segments=[];let segment=[],last=null;
      for (const point of points) {
        if (!point.complete || !valid(point[metric.key])) {
          if(segment.length)segments.push(segment);segment=[];last=null;continue;
        }
        if(last && point.display_run!==last.display_run) {segments.push(segment);segment=[];}
        segment.push({x:x(point.utc),y:y(point[metric.key]),point});last=point;
      }
      if(segment.length)segments.push(segment);
      const values=samples.map(p=>p[metric.key]).filter(valid);
      const latest=points.length?points[points.length-1][metric.key]:null;
      return {...metric,segments,latest:points.at(-1)?.complete?latest:null,peak:values.length?Math.max(...values):null};
    });
    return {points,samples,series,gaps,limits,width,height,left,right,top,bottom,from,to,x,y,maximum,unit,unitName,xTicks,yTicks};
  }
  function node(tag, className, content) {
    const element=document.createElement(tag);
    if(className)element.className=className;
    if(content!==undefined)element.textContent=content;
    return element;
  }
  function svgNode(tag, attributes={}, content) {
    const element=document.createElementNS(NS,tag);
    for(const [key,value] of Object.entries(attributes))element.setAttribute(key,String(value));
    if(content!==undefined)element.textContent=content;
    return element;
  }
  function inspect(view, index) {
    const m=view.model;
    const point=m.points[index];
    if(!point)return;
    view.activeTime=point.utc;
    view.svg.setAttribute('aria-valuenow',String(index));
    view.cursor.replaceChildren(svgNode('line',{x1:m.x(point.utc),x2:m.x(point.utc),y1:m.top,y2:m.height-m.bottom,class:'chart-crosshair'}));
    for(const metric of m.series) {
      if(point.complete && valid(point[metric.key]))view.cursor.append(svgNode('circle',{cx:m.x(point.utc),cy:m.y(point[metric.key]),r:4,fill:metric.color,stroke:'white','stroke-width':2}));
    }
    view.tooltip.replaceChildren(node('strong','',stamp(point.utc,true)));
    for(const metric of m.series) {
      const row=node('div','tooltip-row');const label=node('span','',metric.label);
      const dot=node('i','metric-dot');dot.style.backgroundColor=metric.color;label.prepend(dot);
      row.append(label,node('b','',point.complete?bytes(point[metric.key]):'Unavailable'));view.tooltip.append(row);
    }
    if(!point.complete)view.tooltip.append(node('p','tooltip-note','Incomplete sample · gap retained'));
    view.tooltip.hidden=false;
    const fraction=(m.x(point.utc)-m.left)/(m.width-m.left-m.right);
    view.tooltip.style.left=`${Math.min(98,Math.max(2,m.x(point.utc)/m.width*100))}%`;
    view.tooltip.style.transform=fraction>.6?'translateX(-100%)':fraction<.2?'translateX(0)':'translateX(-50%)';
    view.svg.setAttribute('aria-valuetext',`${stamp(point.utc,true)}. ${m.series.map(s=>s.label+' '+(point.complete?bytes(point[s.key]):'unavailable')).join(', ')}`);
  }
  function paint(view) {
    const width=Math.max(300,Math.floor(view.plot.clientWidth || 900));
    const m=model(view.curve,{...view.options,includeLimits:view.includeLimits},width);view.model=m;
    const svg=view.svg;svg.setAttribute('viewBox',`0 0 ${m.width} ${m.height}`);
    svg.setAttribute('aria-label',`${view.options.title}. Time on the horizontal axis, memory in ${m.unitName} on the vertical axis. Use arrow keys to inspect samples.`);
    svg.replaceChildren(svgNode('title',{},view.options.title));
    const plotBottom=m.height-m.bottom, plotRight=m.width-m.right;
    for(const tick of m.yTicks) {
      svg.append(svgNode('line',{x1:m.left,x2:plotRight,y1:tick.y,y2:tick.y,class:'chart-grid-line'}));
      svg.append(svgNode('text',{x:m.left-12,y:tick.y+4,'text-anchor':'end',class:'chart-axis-label'},tick.label));
    }
    svg.append(svgNode('text',{x:m.left,y:13,class:'chart-axis-title'},`Memory (${m.unitName})`));
    for(const tick of m.xTicks) {
      svg.append(svgNode('line',{x1:tick.x,x2:tick.x,y1:plotBottom,y2:plotBottom+5,class:'chart-axis-line'}));
      svg.append(svgNode('text',{x:tick.x,y:plotBottom+23,'text-anchor':'middle',class:'chart-axis-label'},tick.label));
    }
    svg.append(svgNode('text',{x:plotRight,y:m.height-7,'text-anchor':'end',class:'chart-axis-title'},'Time · local'));
    for(const gap of m.gaps)svg.append(svgNode('rect',{x:m.x(gap.from),y:m.top,width:Math.max(1,m.x(gap.to)-m.x(gap.from)),height:plotBottom-m.top,class:'chart-gap'}));
    for(const limit of m.limits) {
      if(limit>m.maximum)continue;
      svg.append(svgNode('line',{x1:m.left,x2:plotRight,y1:m.y(limit),y2:m.y(limit),class:'chart-threshold'}));
      svg.append(svgNode('text',{x:plotRight-4,y:m.y(limit)-5,'text-anchor':'end',class:'chart-threshold-label'},bytes(limit)));
    }
    for(const metric of m.series)for(const segment of metric.segments) {
      if(segment.length===1)svg.append(svgNode('circle',{cx:segment[0].x,cy:segment[0].y,r:2.7,fill:metric.color}));
      else svg.append(svgNode('path',{d:segment.map((p,i)=>`${i?'L':'M'}${p.x.toFixed(2)} ${p.y.toFixed(2)}`).join(' '),fill:'none',stroke:metric.color,'stroke-width':2.4,'stroke-linejoin':'round','stroke-linecap':'round','vector-effect':'non-scaling-stroke',class:'chart-series'}));
    }
    for(const [i,stage] of (view.options.stages||[]).entries()) {
      const from=Math.max(m.from,stage.started),to=Math.min(m.to,stage.ended||m.to);
      if(to<from)continue;
      const band=svgNode('rect',{x:m.x(from),y:plotBottom+31+(i%2)*5,width:Math.max(2,m.x(to)-m.x(from)),height:4,fill:['#2563eb','#0d9488','#8b5cf6','#d97706'][i%4],opacity:.6});
      band.append(svgNode('title',{},stage.label));svg.append(band);
    }
    view.cursor=svgNode('g',{'aria-hidden':'true'});svg.append(view.cursor);
    view.legend.replaceChildren();
    for(const metric of m.series) {
      const item=node('div','chart-legend-item');const dot=node('i','metric-dot');dot.style.backgroundColor=metric.color;
      const label=node('span','',metric.label);label.prepend(dot);
      item.append(label,node('strong','',bytes(metric.latest)),node('small','',`Peak ${bytes(metric.peak)}`));view.legend.append(item);
    }
    const gapNote=(m.gaps.length?' · gaps shown in gray':'')+(view.curve?.gaps?.length?' · read/retention gaps reported':'');
    view.caption.textContent=m.points.length ? `${stamp(m.from,true)} — ${stamp(m.to,true)} · ${m.points.length} display points${gapNote}` : 'Waiting for retained samples';
    const outside=m.limits.filter(limit=>limit>m.maximum);
    view.thresholdNote.textContent=outside.length?`Reference thresholds ${outside.map(bytes).join(' / ')} are above this view. Select “Show thresholds” for the full scale.`:'';
    view.empty.hidden=m.samples.length>0;
    view.empty.textContent=m.points.length?'No valid samples in this interval':(view.options.emptyMessage||'No samples yet');
    svg.setAttribute('aria-valuemin','0');svg.setAttribute('aria-valuemax',String(Math.max(0,m.points.length-1)));
    if(view.activeTime!==null && m.points.length)inspect(view,nearest(m.points,view.activeTime));
    else {svg.setAttribute('aria-valuenow','0');svg.removeAttribute('aria-valuetext');view.tooltip.hidden=true;}
  }
  function nearest(points, utc) {
    let low=0,high=points.length-1;
    while(low<high) {const mid=Math.floor((low+high)/2);if(points[mid].utc<utc)low=mid+1;else high=mid;}
    return low>0 && Math.abs(points[low-1].utc-utc)<Math.abs(points[low].utc-utc)?low-1:low;
  }
  function render(container, curve, options={}) {
    let view=views.get(container);
    if(!view) {
      container.classList.add('memory-chart');
      const header=node('div','chart-header'), heading=node('div','chart-heading');
      const title=node('h3',''),description=node('p','muted');heading.append(title,description);
      const toggle=node('button','quiet-button','Show thresholds');toggle.type='button';toggle.hidden=true;
      header.append(heading,toggle);
      const legend=node('div','chart-legend'),plot=node('div','chart-plot');
      const svg=svgNode('svg',{role:'slider',tabindex:0,'aria-label':'Memory chart'});
      const tooltip=node('div','chart-tooltip');tooltip.hidden=true;
      const empty=node('div','chart-empty');empty.hidden=true;
      const caption=node('p','chart-caption'),thresholdNote=node('p','chart-reference-note');
      plot.append(svg,tooltip,empty);container.append(header,legend,plot,caption,thresholdNote);
      view={container,title,description,toggle,legend,plot,svg,tooltip,empty,caption,thresholdNote,activeTime:null,includeLimits:false,identity:options.identity};views.set(container,view);
      toggle.onclick=()=>{view.includeLimits=!view.includeLimits;toggle.setAttribute('aria-pressed',String(view.includeLimits));toggle.textContent=view.includeLimits?'Fit observed values':'Show thresholds';paint(view);};
      svg.addEventListener('pointermove',event=>{
        if(!view.model.points.length)return;
        const bounds=svg.getBoundingClientRect();const px=(event.clientX-bounds.left)/bounds.width*view.model.width;
        const fraction=Math.max(0,Math.min(1,(px-view.model.left)/(view.model.width-view.model.left-view.model.right)));
        inspect(view,nearest(view.model.points,view.model.from+fraction*(view.model.to-view.model.from)));
      });
      const hide=()=>{view.activeTime=null;view.tooltip.hidden=true;view.cursor?.replaceChildren();};
      svg.addEventListener('pointerleave',hide);svg.addEventListener('blur',hide);
      svg.addEventListener('keydown',event=>{
        if(event.key==='Escape'){hide();return;}
        if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key) || !view.model.points.length)return;
        event.preventDefault();let index=view.activeTime===null?view.model.points.length-1:nearest(view.model.points,view.activeTime);
        if(event.key==='Home')index=0;else if(event.key==='End')index=view.model.points.length-1;else index+=event.key==='ArrowRight'?1:-1;
        inspect(view,Math.max(0,Math.min(view.model.points.length-1,index)));
      });
      if(typeof ResizeObserver!=='undefined') {view.resize=new ResizeObserver(()=>paint(view));view.resize.observe(plot);}
    }
    if(view.identity!==options.identity) {view.includeLimits=false;view.activeTime=null;view.tooltip.hidden=true;view.identity=options.identity;view.toggle.textContent='Show thresholds';}
    view.curve=curve||{};view.options=options;
    view.title.textContent=options.title||'Memory';view.description.textContent=options.description||'';
    view.toggle.hidden=!(options.limits?.length);view.toggle.setAttribute('aria-pressed',String(view.includeLimits));
    paint(view);
  }
  return {render,model,bytes,stamp};
})();
