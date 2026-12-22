/* HOROLOGIUM — dark-locked, wallpaper-reactive, horological */
(function(){
'use strict';
const NS='http://www.w3.org/2000/svg';
const app={wallN:1,frozen:null};
const params=new URLSearchParams(location.search);
app.wallN=Math.min(3,Math.max(1,parseInt(params.get('wall')||'1',10)||1));
const wallSrc='assets/wall-'+app.wallN+'.jpg';
const tParam=(params.get('time')||'').trim();
const mT=tParam.match(/^(\d{2}):(\d{2})/);
document.getElementById('bg').style.backgroundImage='url("'+wallSrc+'")';

const el=(name,attrs)=>{const n=document.createElementNS(NS,name);if(attrs)for(const k in attrs)n.setAttribute(k,attrs[k]);return n;};
const fmt2=n=>String(n).padStart(2,'0');
function hslToRgb(h,s,l){
  s/=100;l/=100;const k=n=>(n+h/30)%12;
  const a=s*Math.min(l,1-l);
  const f=n=>l-a*Math.max(-1,Math.min(k(n)-3,Math.min(9-k(n),1)));
  return [Math.round(255*f(0)),Math.round(255*f(8)),Math.round(255*f(4))];
}
const rgbStr=(h,s,l)=>'rgb('+hslToRgb(h,s,l).join(',')+')';
const rgbaStr=(h,s,l,a)=>{const c=hslToRgb(h,s,l);return 'rgba('+c[0]+','+c[1]+','+c[2]+','+a+')';};
function hueFamily(h){
  const names=[[8,'amber'],[28,'copper'],[42,'gold'],[95,'chartreuse'],[160,'emerald'],[190,'teal'],[215,'azure'],[250,'violet'],[285,'purple'],[325,'magenta'],[360,'crimson']];
  for(let i=0;i<names.length;i++)if(h<names[i][0])return names[i][1];
  return 'crimson';
}

/* ── palette extraction ── */
function pixelHsl(r,g,b){
  r/=255;g/=255;b/=255;
  const mx=Math.max(r,g,b),mn=Math.min(r,g,b),d=mx-mn;
  const l=(mx+mn)/2; let h=0,s=0;
  if(d){
    s=d/(2-mx-mn);
    if(mx===r)h=(g-b)/d+(g<b?6:0);
    else if(mx===g)h=(b-r)/d+2;
    else h=(r-g)/d+4;
    h*=60;
  }
  return [h,s*100,l*100];
}
function applyPalette(img){
  if(!img)return;
  try{
    const c=document.createElement('canvas');c.width=28;c.height=16;
    const ctx=c.getContext('2d',{willReadFrequently:true});
    ctx.drawImage(img,0,0,28,16);
    const data=ctx.getImageData(0,0,28,16).data;
    let rSum=0,gSum=0,bSum=0,n=0;
    const buckets=new Map();
    for(let i=0;i<data.length;i+=4){
      const r=data[i],g=data[i+1],b=data[i+2];
      rSum+=r;gSum+=g;bSum+=b;n++;
      const [h,s,l]=pixelHsl(r,g,b);
      if(s>15&&l>9&&l<82){
        const bucket=Math.round(h/6)%60;
        const w=s*s*(l<58?1:0.85);
        buckets.set(bucket,(buckets.get(bucket)||0)+w);
      }
    }
    const avg=[rSum/n,gSum/n,bSum/n];
    const [ah,as,al]=pixelHsl(avg[0],avg[1],avg[2]);
    let bestBucket=null,bestW=0;
    buckets.forEach((w,bucket)=>{if(w>bestW){bestW=w;bestBucket=bucket;}});
    let hue=bestBucket==null?(as>12?ah:34):(bestBucket*6)%360;
    if(bestW<30&&as>14)hue=ah;
    const sec=(hue+152)%360;
    const surfSat=Math.min(15,Math.max(8,Math.round(as*0.42)));
    const root=document.documentElement.style;
    root.setProperty('--accent',rgbStr(hue,66,58));
    root.setProperty('--accent-hi',rgbStr(hue,80,74));
    root.setProperty('--accent-dim',rgbStr(hue,46,36));
    root.setProperty('--accent-2',rgbStr(sec,56,60));
    root.setProperty('--accent-soft',rgbaStr(hue,66,58,.16));
    root.setProperty('--glow',rgbaStr(hue,82,60,.26));
    root.setProperty('--surf0',rgbStr(hue,surfSat,8));
    root.setProperty('--surf1',rgbStr(hue,surfSat,11.5));
    root.setProperty('--surf2',rgbStr(hue,surfSat,15.5));
    root.setProperty('--surf3',rgbStr(hue,surfSat,19.5));
    const glowEl=document.getElementById('glow');
    if(glowEl)glowEl.style.background='radial-gradient(58% 68% at 44% 46%, '+rgbaStr(hue,84,62,.26)+' 0%, transparent 66%)';
    document.title='Horologium — '+hueFamily(hue)+' hour';
  }catch(err){}
}
const wallImg=new Image();
wallImg.onload=()=>applyPalette(wallImg);
wallImg.src=wallSrc;

/* ── arch ornament ── */
function drawArch(){
  const panel=document.querySelector('.hero');
  const svg=document.getElementById('archSvg');
  if(!panel||!svg)return;
  const w=panel.clientWidth,h=panel.clientHeight;
  if(!w||!h)return;
  svg.setAttribute('viewBox','0 0 '+w+' '+h);
  svg.setAttribute('width',w);svg.setAttribute('height',h);
  svg.innerHTML='';
  const cx=w/2,apexY=30,bottom=h-22;
  const halfW=Math.min(w*0.36,430);
  const midFrac=(bottom-apexY)*0.44;
  const mk=(hw,ay,op,sw)=>{
    const d='M '+(cx-hw)+' '+bottom+' L '+(cx-hw)+' '+(ay+midFrac)
      +' C '+(cx-hw)+' '+(ay+(bottom-ay)*.16)+' '+(cx-hw*0.55)+' '+(ay+10)+' '+cx+' '+ay
      +' C '+(cx+hw*0.55)+' '+(ay+10)+' '+(cx+hw)+' '+(ay+(bottom-ay)*.16)+' '+(cx+hw)+' '+(ay+midFrac)
      +' L '+(cx+hw)+' '+bottom;
    svg.appendChild(el('path',{d:d,fill:'none',stroke:'rgba(211,162,94,'+op+')','stroke-width':sw,'stroke-linecap':'round'}));
  };
  mk(halfW,apexY,0.36,2.4);
  mk(halfW-16,apexY+20,0.15,1.6);
  const dm=el('rect',{x:cx-6.5,y:apexY-6.5,width:13,height:13,rx:2,transform:'rotate(45 '+cx+' '+apexY+')',fill:'rgba(211,162,94,.85)',stroke:'rgba(0,0,0,.4)','stroke-width':1});
  svg.appendChild(dm);
  for(let i=0;i<9;i++){
    const t=i/8,x=cx-halfW+(2*halfW)*t;
    svg.appendChild(el('line',{x1:x,y1:bottom-6,x2:x,y2:bottom+4,stroke:'rgba(211,162,94,.42)','stroke-width':1.6,'stroke-linecap':'round'}));
  }
}
window.addEventListener('load',drawArch);
window.addEventListener('resize',drawArch);

/* ── gear builder ── */
function buildGear(svg,opts){
  const id=opts.id,cx=opts.cx||32,cy=opts.cy||32,outer=opts.outer||29,root=opts.root||21,teeth=opts.teeth||10,hole=opts.hole===undefined?10:opts.hole;
  const step=Math.PI*2/teeth;
  let d='';
  for(let i=0;i<teeth;i++){
    const a=i*step;
    const pts=[[a,root],[a+step*.2,outer],[a+step*.48,outer],[a+step*.68,root],[a+step,root]];
    for(let j=0;j<pts.length;j++){
      const x=cx+Math.cos(pts[j][0])*pts[j][1], y=cy+Math.sin(pts[j][0])*pts[j][1];
      d+=(i===0&&j===0?'M':'L')+x.toFixed(2)+' '+y.toFixed(2);
    }
  }
  d+='Z';
  const defs=el('defs');
  const rg=el('radialGradient',{id:id,cx:'36%',cy:'30%',r:'78%'});
  [['0%','#ffe6a8'],['45%','#c99a58'],['100%','#4d3517']].forEach(s=>rg.appendChild(el('stop',{offset:s[0],'stop-color':s[1]})));
  defs.appendChild(rg);
  svg.appendChild(defs);
  svg.appendChild(el('path',{d:d,fill:'url(#'+id+')',stroke:'rgba(20,12,4,.55)','stroke-width':1.5}));
  if(hole>0){
    svg.appendChild(el('circle',{cx:cx,cy:cy,r:hole,fill:'#0d0a13',stroke:'rgba(211,162,94,.75)','stroke-width':1.4}));
    const spokeR=(hole+outer)/2+1;
    for(let i=0;i<5;i++){
      const a=i/5*Math.PI*2 - Math.PI/2;
      svg.appendChild(el('circle',{cx:(cx+Math.cos(a)*spokeR).toFixed(1),cy:(cy+Math.sin(a)*spokeR).toFixed(1),r:2.4,fill:'rgba(12,8,4,.85)'}));
    }
  }
}
function initGears(){
  const l=document.getElementById('gearL');
  const r=document.getElementById('gearR');
  const a=document.getElementById('albumGear');
  if(l){l.setAttribute('viewBox','0 0 64 64');l.setAttribute('width','72');l.setAttribute('height','72');buildGear(l,{id:'gL',cx:32,cy:32,outer:29,root:20.5,teeth:11,hole:8.5});}
  if(r){r.setAttribute('viewBox','0 0 64 64');r.setAttribute('width','54');r.setAttribute('height','54');buildGear(r,{id:'gR',cx:32,cy:32,outer:29,root:20,teeth:9,hole:7.5});}
  if(a){a.setAttribute('viewBox','0 0 64 64');buildGear(a,{id:'gA',cx:32,cy:32,outer:26,root:18.5,teeth:10,hole:8.5});}
}

/* ── clock face ── */
const CX=240,CY=240;
function buildClock(){
  const svg=document.getElementById('clock');
  svg.innerHTML='';
  const defs=el('defs');
  const rg=(id,stops,cx,cy,r)=>{const g=el('radialGradient',{id:id,cx:cx,cy:cy,r:r});stops.forEach(s=>g.appendChild(el('stop',{offset:s[0],'stop-color':s[1]})));defs.appendChild(g);};
  rg('brassRing',[['0%','#ffe6a8'],['38%','#cfa054'],['75%','#7d5a29'],['100%','#3f2d13']],'36%','30%','78%');
  rg('faceGrad',[['0%','#262035'],['62%','#181322'],['100%','#0e0b16']],'50%','46%','72%');
  rg('moonSilver',[['0%','#fff8e6'],['100%','#b6a789']],'38%','32%','80%');
  const lg=el('linearGradient',{id:'handBrass',x1:'0',y1:'0',x2:'0',y2:'1'});
  [['0%','#f6d79a'],['100%','#8a6835']].forEach(s=>lg.appendChild(el('stop',{offset:s[0],'stop-color':s[1]})));
  defs.appendChild(lg);
  svg.appendChild(defs);

  svg.appendChild(el('circle',{cx:CX,cy:CY,r:229,fill:'url(#brassRing)',stroke:'rgba(0,0,0,.5)','stroke-width':2}));
  svg.appendChild(el('circle',{cx:CX,cy:CY,r:222,fill:'none',stroke:'rgba(255,238,205,.22)','stroke-width':1.2}));
  for(let i=0;i<24;i++){
    const a=i/24*Math.PI*2;
    const rx=CX+Math.cos(a)*214, ry=CY+Math.sin(a)*214;
    svg.appendChild(el('circle',{cx:rx.toFixed(1),cy:ry.toFixed(1),r:3.1,fill:'url(#brassRing)',stroke:'rgba(0,0,0,.4)','stroke-width':.7}));
    svg.appendChild(el('circle',{cx:(rx-1).toFixed(1),cy:(ry-1).toFixed(1),r:1.1,fill:'rgba(255,246,224,.85)'}));
  }
  svg.appendChild(el('circle',{cx:CX,cy:CY,r:200,fill:'url(#faceGrad)',stroke:'rgba(255,255,255,.05)','stroke-width':1.4}));
  svg.appendChild(el('circle',{cx:CX,cy:CY,r:203,fill:'none',stroke:'rgba(211,162,94,.3)','stroke-width':1.4}));
  [172,150,128].forEach(r=>{
    svg.appendChild(el('circle',{cx:CX,cy:CY,r:r,fill:'none',stroke:'rgba(211,162,94,.10)','stroke-width':1,'stroke-dasharray':'1 5'}));
  });
  for(let m=0;m<60;m++){
    const a=m/60*Math.PI*2;
    const isHour=m%5===0;
    const r1=184, len=isHour?13:6;
    svg.appendChild(el('line',{x1:(CX+Math.sin(a)*r1).toFixed(1),y1:(CY-Math.cos(a)*r1).toFixed(1),
      x2:(CX+Math.sin(a)*(r1-len)).toFixed(1),y2:(CY-Math.cos(a)*(r1-len)).toFixed(1),
      stroke:isHour?'#dcbf87':'rgba(232,224,208,.34)','stroke-width':isHour?3.4:1.6,'stroke-linecap':'round'}));
  }
  const ROMS=['XII','I','II','III','IIII','V','VI','VII','VIII','IX','X','XI'];
  for(let k=1;k<=12;k++){
    const a=k*30*Math.PI/180, rr=149;
    const x=CX+Math.sin(a)*rr, y=CY-Math.cos(a)*rr;
    const t=el('text',{x:x.toFixed(1),y:(y+1).toFixed(1),'text-anchor':'middle','dominant-baseline':'central',
      'font-family':'Cinzel, serif','font-weight':600,'font-size':k===4?20:21,fill:'#d9c9a4','letter-spacing':'1'});
    t.textContent=ROMS[k-1];
    svg.appendChild(t);
  }
  // moon dial
  const moonG=el('g',{transform:'translate('+CX+' '+(CY-118)+')'});
  moonG.appendChild(el('circle',{cx:0,cy:0,r:22.5,fill:'#0f0c17','stroke-width':2.2,style:'stroke:var(--brass)'}));
  moonG.appendChild(el('circle',{cx:0,cy:0,r:18.5,fill:'#1b1526'}));
  const lit=el('path',{id:'moonLit',d:'',fill:'url(#moonSilver)'});
  moonG.appendChild(lit);
  moonG.appendChild(el('circle',{cx:0,cy:0,r:17.5,fill:'none',stroke:'rgba(255,255,255,.10)','stroke-width':1}));
  svg.appendChild(moonG);
  // date window
  const dw=el('g',{transform:'translate('+CX+' '+(CY+118)+')'});
  dw.appendChild(el('rect',{x:-30,y:-19,width:60,height:38,rx:8,fill:'#0f0c17','stroke-width':2.2,style:'stroke:var(--brass)'}));
  dw.appendChild(el('rect',{x:-26,y:-15,width:52,height:30,rx:5,fill:'none',stroke:'rgba(255,255,255,.08)','stroke-width':1}));
  const dtxt=el('text',{x:0,y:2,'text-anchor':'middle','dominant-baseline':'central','font-family':'Fraunces, serif','font-weight':600,'font-size':24,fill:'#e8dcc0'});
  dtxt.id='dateNum';
  dw.appendChild(dtxt);
  svg.appendChild(dw);
  // hands
  const hour=el('g',{id:'hourHand'});
  hour.innerHTML='<path d="M -6.5 26 L -3.1 -52 L 0 -112 L 3.1 -52 L 6.5 26 Z" fill="url(#handBrass)" stroke="rgba(0,0,0,.45)" stroke-width="1"/>'
    +'<path d="M 0 -100 L 0 12" stroke="rgba(255,241,214,.85)" stroke-width="2" stroke-linecap="round" fill="none"/>';
  const minute=el('g',{id:'minuteHand'});
  minute.innerHTML='<path d="M -4.5 26 L -2.4 -58 L 0 -156 L 2.4 -58 L 4.5 26 Z" fill="url(#handBrass)" stroke="rgba(0,0,0,.45)" stroke-width="1"/>'
    +'<path d="M 0 -140 L 0 14" stroke="rgba(255,241,214,.85)" stroke-width="1.8" stroke-linecap="round" fill="none"/>';
  const second=el('g',{id:'secondHand'});
  second.innerHTML='<line x1="0" y1="44" x2="0" y2="-168" stroke-width="2.3" stroke-linecap="round" style="stroke:var(--accent)"/>'
    +'<circle cx="0" cy="44" r="5.5" stroke-width="1" style="fill:var(--accent);stroke:rgba(0,0,0,.35)"/>'
    +'<circle cx="0" cy="-168" r="4" style="fill:var(--accent-hi)"/>';
  svg.appendChild(hour);svg.appendChild(minute);svg.appendChild(second);
  // center cap
  svg.appendChild(el('circle',{cx:CX,cy:CY,r:13.5,fill:'url(#brassRing)',stroke:'rgba(0,0,0,.5)','stroke-width':1.6}));
  svg.appendChild(el('circle',{cx:CX-2.5,cy:CY-2.5,r:4.6,fill:'#2b1d0d'}));
  svg.appendChild(el('circle',{cx:CX,cy:CY,r:2.2,fill:'#e3bd74'}));
  // gothic accent flourishes inside face
  svg.appendChild(el('circle',{cx:CX,cy:CY+48,r:2,fill:'rgba(211,162,94,.62)'}));
  svg.appendChild(el('circle',{cx:CX,cy:CY-66,r:2,fill:'rgba(211,162,94,.62)'}));
}

/* ── moon ── */
function moonPath(phase){
  const r=14.5;
  phase=((phase%1)+1)%1;
  const rx=Math.abs(Math.cos(2*Math.PI*phase))*r;
  if(phase<0.5){
    // waxing — lit on the right
    return 'M 0 '+(-r)+' A '+r+' '+r+' 0 0 1 0 '+r
      +' A '+rx.toFixed(2)+' '+r+' 0 0 '+(phase<0.25?0:1)+' 0 '+(-r)+' Z';
  }
  // waning — lit on the left
  return 'M 0 '+(-r)+' A '+r+' '+r+' 0 0 0 0 '+r
    +' A '+rx.toFixed(2)+' '+r+' 0 0 '+(phase>=0.75?1:0)+' 0 '+(-r)+' Z';
}
function moonPhase(ts){
  const synodic=29.530588853;
  const knownNew=new Date('2000-01-06T18:14:00Z').getTime();
  const d=(ts-knownNew)/86400000;
  return (((d%synodic)+synodic)%synodic)/synodic;
}
const MOON_NAMES=[[0.033,'New moon'],[0.216,'Waxing crescent'],[0.283,'First quarter'],[0.466,'Waxing gibbous'],[0.533,'Full moon'],[0.716,'Waning gibbous'],[0.783,'Last quarter'],[0.966,'Waning crescent'],[1.05,'New moon']];
function moonName(phase){
  for(let i=0;i<MOON_NAMES.length;i++)if(phase<MOON_NAMES[i][0])return MOON_NAMES[i][1];
  return 'Full moon';
}

/* ── calendar ── */
const MONTH_NAMES=['January','February','March','April','May','June','July','August','September','October','November','December'];
const DOW=['S','M','T','W','T','F','S'];
const DOW_LONG=['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
function ordinal(n){
  const s=['th','st','nd','rd'], v=n%100;
  return s[(v-20)%10]||s[v]||'th';
}
function buildCalendar(now){
  const month=now.getMonth(), year=now.getFullYear(), today=now.getDate();
  const dim=new Date(year,month+1,0).getDate();
  const startDow=new Date(year,month,1).getDay();
  document.getElementById('calMonth').textContent=MONTH_NAMES[month].toUpperCase();
  document.getElementById('calYear').textContent=year;
  const grid=document.getElementById('calGrid');
  grid.innerHTML='';
  DOW.forEach(ch=>{const s=document.createElement('span');s.className='cal-dow';s.textContent=ch;grid.appendChild(s);});
  for(let i=0;i<startDow;i++){const s=document.createElement('span');s.className='cal-cell blank';grid.appendChild(s);}
  for(let day=1;day<=dim;day++){
    const s=document.createElement('span');
    s.className='cal-cell'+(day===today?' today':'');
    s.textContent=day;
    grid.appendChild(s);
  }
  document.getElementById('dateWeekday').textContent=DOW_LONG[now.getDay()].toUpperCase();
  document.getElementById('dateLine').textContent='the '+today+ordinal(today)+' of '+MONTH_NAMES[month];
}

/* ── world strip ── */
function updateWorld(now){
  document.querySelectorAll('#worldStrip .world-time').forEach(cell=>{
    const tz=parseInt(cell.dataset.tz,10)||0;
    const d2=new Date(now.getTime()+tz*3600000);
    cell.textContent=fmt2(d2.getUTCHours())+':'+fmt2(d2.getUTCMinutes());
  });
}

/* ── gauges ── */
function buildGauges(){
  const wrap=document.getElementById('gauges');
  wrap.innerHTML='';
  const gauges=[
    {label:'CPU',value:34,fmt:v=>v+'%',pct:34},
    {label:'MEM',value:61,fmt:v=>v+'%',pct:61},
    {label:'CORE',value:47.2,fmt:v=>v.toFixed(1)+'°C',pct:62}
  ];
  gauges.forEach(gdef=>{
    const div=document.createElement('div');
    div.className='gauge';
    div.innerHTML='<span class="gauge-label">'+gdef.label+'</span>'
      +'<svg viewBox="0 0 112 76" aria-hidden="true">'
      +'<defs><linearGradient id="gBras" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#f6d79a"/><stop offset="100%" stop-color="#7d5a29"/></linearGradient></defs>'
      +'<path class="gauge-bezel" d="M 12 66 A 46 46 0 0 1 100 66" fill="none" stroke="url(#gBras)" stroke-width="13" stroke-linecap="round" stroke-opacity=".5"/>'
      +'<path class="gauge-track" d="M 12 66 A 46 46 0 0 1 100 66" fill="none" stroke-width="7.5" stroke-linecap="round" stroke="#262031"/>'
      +'<path class="gauge-fill" d="M 12 66 A 46 46 0 0 1 100 66" fill="none" stroke-width="6" stroke-linecap="round" stroke-dasharray="0 144.5"/>'
      +'<g class="gauge-ticks"></g>'
      +'<line class="gauge-needle" x1="56" y1="66" x2="56" y2="34" stroke="#f2e2c4" stroke-width="3" stroke-linecap="round"/>'
      +'<circle cx="56" cy="66" r="5.5" fill="url(#gBras)" stroke="rgba(0,0,0,.4)" stroke-width="1.2"/>'
      +'</svg>'
      +'<span class="gauge-value">'+gdef.fmt(gdef.value)+'</span>';
    wrap.appendChild(div);
    const svg=div.querySelector('svg');
    const ticks=svg.querySelector('.gauge-ticks');
    for(let i=0;i<=8;i++){
      const a=Math.PI-(i/8)*Math.PI;
      const r1=46,r2=(i%2===0)?36.5:41;
      ticks.appendChild(el('line',{x1:(56+Math.cos(a)*r1).toFixed(1),y1:(66-Math.sin(a)*r1).toFixed(1),
        x2:(56+Math.cos(a)*r2).toFixed(1),y2:(66-Math.sin(a)*r2).toFixed(1),stroke:'rgba(232,220,205,.34)','stroke-width':i%2===0?1.8:1.2,'stroke-linecap':'round'}));
    }
    const fill=div.querySelector('.gauge-fill');
    const needle=div.querySelector('.gauge-needle');
    const len=144.5*(gdef.pct/100);
    requestAnimationFrame(()=>{
      fill.setAttribute('stroke-dasharray',len.toFixed(1)+' 144.5');
      const a=Math.PI-(gdef.pct/100)*Math.PI;
      needle.setAttribute('x2',(56+Math.cos(a)*30).toFixed(1));
      needle.setAttribute('y2',(66-Math.sin(a)*30).toFixed(1));
    });
  });
}

/* ── time + clock ── */
function fmtTime(now){return fmt2(now.getHours())+':'+fmt2(now.getMinutes());}
function updateClock(frozen){
  const now=frozen||new Date();
  const h=now.getHours()%12,m=now.getMinutes(),s=frozen?0:now.getSeconds();
  const hourDeg=h*30+m*0.5, minDeg=m*6+s*0.1, secDeg=s*6;
  document.getElementById('hourHand').setAttribute('transform','translate('+CX+' '+CY+') rotate('+hourDeg.toFixed(2)+')');
  document.getElementById('minuteHand').setAttribute('transform','translate('+CX+' '+CY+') rotate('+minDeg.toFixed(2)+')');
  document.getElementById('secondHand').setAttribute('transform','translate('+CX+' '+CY+') rotate('+secDeg.toFixed(2)+')');
  const label=fmtTime(now);
  document.getElementById('digitalTime').textContent=label;
  document.getElementById('trayClock').textContent=label;
  const phase=moonPhase(now.getTime());
  document.getElementById('moonLit').setAttribute('d',moonPath(phase));
  const today=now.getDate();
  document.getElementById('moonLine').textContent=moonName(phase)+' · the '+today+ordinal(today)+' of '+MONTH_NAMES[now.getMonth()];
  document.getElementById('dateNum').textContent=fmt2(today);
  updateWorld(now);
}
function start(){
  buildClock();
  initGears();
  buildGauges();
  let frozen=null;
  if(mT){
    frozen=new Date();
    frozen.setHours(parseInt(mT[1],10),parseInt(mT[2],10),0,0);
  }
  const now=frozen||new Date();
  buildCalendar(now);
  updateClock(frozen);
  if(!mT)setInterval(()=>updateClock(null),1000);
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start);
else start();
})();
