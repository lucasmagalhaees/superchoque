"""▶️ Página de assistir no navegador: uma "Netflix simplificada" do feed.

Capa com o nome da série, botão Assistir/Continuar, abas de temporada, lista de episódios com miniatura,
duração e quanto você já viu. O player abre por cima, lembra onde parou (no aparelho) e emenda o
próximo episódio. Feed de áudio (podcast) usa a mesma página com player de áudio.
"""
import json
import re
from html import escape

_TPL = r"""<!DOCTYPE html><html lang=pt-br><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name=robots content=noindex><meta name=theme-color content="#0b0b0f">
<title>__TITLE__</title><style>
:root{color-scheme:dark;--bg:#0b0b0f;--card:#16161d;--mut:#9a9aa8;--acc:#e50914}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#f2f2f5;font:15px/1.45 system-ui,-apple-system,sans-serif}
.hero{position:relative;min-height:38vh;display:flex;align-items:flex-end;padding:24px 18px;overflow:hidden}
.hero .bg{position:absolute;inset:-20px;background:#222 center/cover;filter:blur(18px) brightness(.45);transform:scale(1.1)}
.hero::after{content:"";position:absolute;inset:0;background:linear-gradient(transparent 30%,var(--bg))}
.hero .in{position:relative;z-index:1;display:flex;gap:16px;align-items:flex-end;width:100%;max-width:1100px;margin:0 auto}
.hero img.cov{width:110px;height:110px;object-fit:cover;border-radius:12px;box-shadow:0 8px 30px #000a;flex:none}
h1{font-size:clamp(22px,5vw,38px);margin:0 0 6px;line-height:1.1}
.meta{color:var(--mut);font-size:14px}
.cta{margin-top:14px;display:flex;gap:10px;flex-wrap:wrap}
.btn{border:0;border-radius:8px;padding:11px 20px;font:600 16px system-ui;cursor:pointer}
.play{background:#fff;color:#000}.sec{background:#ffffff26;color:#fff}
main{max-width:1100px;margin:auto;padding:4px 14px 60px}
.tabs{display:flex;gap:8px;overflow-x:auto;padding:10px 2px 14px;scrollbar-width:none}
.tab{background:var(--card);border:1px solid #2a2a35;color:#ddd;border-radius:999px;padding:7px 16px;white-space:nowrap;cursor:pointer;font:inherit}
.tab.on{background:#fff;color:#000;border-color:#fff}
.ep{display:flex;gap:14px;align-items:center;padding:10px;border-radius:12px;cursor:pointer}
.ep:hover,.ep:focus{background:var(--card);outline:0}
.num{width:26px;text-align:center;color:var(--mut);font-size:20px;flex:none}
.th{position:relative;width:min(34vw,210px);aspect-ratio:16/9;border-radius:8px;overflow:hidden;background:#222 center/cover;flex:none;display:flex;align-items:center;justify-content:center;font-size:30px}
.th .pb{position:absolute;left:0;bottom:0;height:4px;background:var(--acc)}
.th .ov{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;opacity:0;background:#0006;font-size:34px;transition:.15s}
.ep:hover .ov{opacity:1}
.info{flex:1;min-width:0}.info b{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.info small{color:var(--mut)}.new{background:var(--acc);color:#fff;border-radius:4px;padding:1px 6px;font-size:11px;margin-left:8px;vertical-align:1px}
.empty{color:var(--mut);padding:30px 4px}
#pl{position:fixed;inset:0;background:#000;z-index:10;display:none;flex-direction:column}
#pl.on{display:flex}#pl video,#pl audio{width:100%;flex:1;min-height:0;background:#000}
#pl audio{flex:none;margin:auto 0}
#bar{display:flex;align-items:center;gap:10px;padding:10px 12px;padding-top:max(10px,env(safe-area-inset-top));background:#000c}
#bar .t{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#bar button{background:#ffffff26;color:#fff;border:0;border-radius:8px;padding:8px 12px;font:600 14px system-ui;cursor:pointer}
#nx{position:absolute;right:16px;bottom:80px;display:none;background:#fff;color:#000;border:0;border-radius:8px;padding:12px 18px;font:700 15px system-ui;cursor:pointer}
@media(min-width:900px){#list{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:18px}
.ep{flex-direction:column;align-items:stretch;padding:0;gap:8px;background:none!important}
.ep .num{display:none}.ep .th{width:100%;transition:transform .15s}.ep:hover .th{transform:scale(1.04)}
.info{padding:0 2px}.hero{min-height:44vh}.hero img.cov{width:150px;height:150px}}
#nav{position:sticky;top:0;z-index:5;display:none;gap:10px;align-items:center;padding:10px 14px;
padding-top:max(10px,env(safe-area-inset-top));background:linear-gradient(#000d,#0000)}
#nav a{color:#fff;text-decoration:none;font-weight:600;background:#ffffff1f;border-radius:999px;padding:7px 14px}
#nav select{margin-left:auto;max-width:60vw;background:#ffffff1f;color:#fff;border:0;border-radius:999px;padding:7px 12px;font:inherit}
#nav select option{color:#000}
#tv{display:none}.en{display:none}@media(min-width:900px){.en{display:inline}}
#full{display:none;position:fixed;inset:0;z-index:20;background:var(--bg);padding:30px;text-align:center}
</style></head><body>
<nav id=nav><a id=back href="#">‹ Minha TV</a><select id=sw aria-label="Trocar de série"></select></nav>
<section class=hero><div class=bg style="background-image:url('__COVER__')"></div><div class=in>
<img class=cov src="__COVER__" alt="" onerror="this.remove()">
<div><h1>__TITLE__</h1><div class=meta id=meta></div><div class=cta>
<button class="btn play" id=go>▶ Assistir</button></div></div></div></section>
<main><div class=tabs id=tabs></div><div id=list></div></main>
<div id=pl><div id=bar><button id=cl>✕</button><span class=t id=pt></span><button id=tv>📺 TV</button>
<button id=nb>Próximo ⏭</button></div>
<video id=vid controls playsinline preload=metadata x-webkit-airplay=allow></video>
<audio id=aud controls preload=metadata x-webkit-airplay=allow></audio>
<button id=nx></button></div>
<div id=full><h2>📺 Lotado</h2><p>Tem gente demais assistindo agora. Tentando de novo…</p></div>
<script>
const D=__DATA__,K='sc-'+D.token,eps=D.eps;
const ls={get(k,d){try{return JSON.parse(localStorage.getItem(K+k))??d}catch(e){return d}},
set(k,v){try{localStorage.setItem(K+k,JSON.stringify(v))}catch(e){}}};
const $=id=>document.getElementById(id);
const SP=D.prog||{};  // progresso salvo no servidor (vale em qualquer aparelho)
function getP(id){return Math.max(ls.get('p'+id,0)||0,SP[id]||0)}
let lastSync=0;
function setP(id,t,force){ls.set('p'+id,t);SP[id]=t;const n=Date.now();
  if(D.save&&(force||n-lastSync>10000)){lastSync=n;const e=eps.find(x=>x.id===id);
    fetch(D.save,{method:'POST',keepalive:true,headers:{'Content-Type':'application/json'},
      body:JSON.stringify({ep:id,feed:D.feed,t:Math.round(t),dur:e?e.dur:0})}).catch(()=>{})}}
if(D.last&&!ls.get('last',null))ls.set('last',D.last);
if(D.home){$('nav').style.display='flex';$('back').href=D.home;
  $('sw').innerHTML=D.others.map(o=>`<option value="${o.url}"${o.me?' selected':''}>${o.name.replace(/</g,'&lt;')}</option>`).join('');
  $('sw').onchange=()=>location.href=$('sw').value;if(D.others.length<2)$('sw').style.display='none'}
const seasons=[...new Set(eps.map(e=>e.season))];
let season=ls.get('season',null);if(!seasons.includes(season))season=eps.length?eps[nextUp()].season:1;
let cur=-1,timer=null;
function fmt(s){s=Math.floor(s||0);const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
return h?`${h}h${String(m).padStart(2,'0')}`:`${m} min`}
function seen(e){const p=getP(e.id);return e.dur?Math.min(1,p/e.dur):0}
function nextUp(){const last=ls.get('last',null);const i=eps.findIndex(e=>e.id===last);
if(i>=0&&seen(eps[i])<.92)return i;if(i>=0&&i+1<eps.length)return i+1;return 0}
function draw(){
  $('meta').textContent=(D.series?`${seasons.length} temporada${seasons.length>1?'s':''} · `:'')+`${eps.length} episódio${eps.length!==1?'s':''}`;
  const n=nextUp(),e=eps[n];
  $('go').textContent=!eps.length?'Sem episódios':(ls.get('last',null)?'▶ Continuar ':'▶ Assistir ')+(e?(D.series?`T${e.season}:E${e.ep}`:''):'');
  $('go').onclick=()=>eps.length&&play(n);
  $('tabs').innerHTML=D.series&&seasons.length>1?seasons.map(s=>`<button class="tab${s===season?' on':''}" data-s="${s}">Temporada ${s}</button>`).join(''):'';
  document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{season=+b.dataset.s;ls.set('season',season);draw()});
  const list=eps.map((e,i)=>[e,i]).filter(([e])=>!D.series||e.season===season);
  $('list').innerHTML=list.length?list.map(([e,i])=>`<div class=ep tabindex=0 data-i="${i}">
   <div class=num>${D.series?e.ep:''}</div>
   <div class=th style="${e.video?`background-image:url('${e.thumb}')`:''}">${e.video?'':'🎧'}<div class=ov>▶</div>
   <div class=pb style="width:${Math.round(seen(e)*100)}%"></div></div>
   <div class=info><b>${esc(e.title)}</b><small>${D.series?`<span class=en>Ep ${e.ep} · </span>`:''}${fmt(e.dur)}${e.new?'<span class=new>NOVO</span>':''}${seen(e)>.92?' · ✓ visto':''}</small></div></div>`).join('')
   :'<p class=empty>Nenhum episódio ainda.</p>';
  document.querySelectorAll('.ep').forEach(d=>{d.onclick=()=>play(+d.dataset.i);d.onkeydown=k=>{if(k.key==='Enter')play(+d.dataset.i)}});
}
function esc(s){return s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function media(){return eps[cur]&&eps[cur].video?$('vid'):$('aud')}
function play(i){
  if(i<0||i>=eps.length)return;cur=i;const e=eps[i];ls.set('last',e.id);
  $('vid').style.display=e.video?'block':'none';$('aud').style.display=e.video?'none':'block';
  $('vid').pause();$('aud').pause();const m=media();
  m.src=e.src;if(e.video)m.poster=e.thumb;
  const at=getP(e.id);m.onloadedmetadata=()=>{if(at>5&&at<(m.duration||e.dur)-15)m.currentTime=at};
  m.play().catch(()=>{});$('pl').classList.add('on');
  $('pt').textContent=(D.series?`T${e.season}:E${e.ep} · `:'')+e.title;$('nb').style.display=i+1<eps.length?'':'none';
  $('nx').style.display='none';clearInterval(timer);
  m.onpause=()=>setP(e.id,m.currentTime,true);
  timer=setInterval(()=>{if(!m.paused)setP(e.id,m.currentTime);
    const left=(m.duration||0)-m.currentTime;
    if(i+1<eps.length&&m.duration&&left<20&&left>0){$('nx').style.display='block';$('nx').textContent=`Próximo episódio em ${Math.ceil(left)}s ⏭`}
    else $('nx').style.display='none'},1000);
  if(document.fullscreenEnabled&&e.video&&innerWidth<800)m.requestFullscreen?.().catch(()=>{});
}
function close(){const m=media();if(eps[cur])setP(eps[cur].id,m.currentTime,true);m.pause();clearInterval(timer);$('pl').classList.remove('on');draw()}
// 📺 TV: AirPlay (Safari no iPhone/Mac) ou Chromecast/Smart TV (Chrome no Android, Remote Playback API)
function tvSetup(){const v=$('vid'),b=$('tv');
  if(window.WebKitPlaybackTargetAvailabilityEvent){
    v.addEventListener('webkitplaybacktargetavailabilitychanged',ev=>{b.style.display=ev.availability==='available'?'':'none'});
    b.textContent='📺 AirPlay';b.onclick=()=>media().webkitShowPlaybackTargetPicker();
  }else if(v.remote&&v.remote.watchAvailability){
    v.remote.watchAvailability(a=>{b.style.display=a?'':'none'}).catch(()=>{b.style.display=''});
    b.textContent='📺 Transmitir';b.onclick=()=>media().remote.prompt().catch(()=>{});
  }}
tvSetup();
$('cl').onclick=close;$('nb').onclick=()=>play(cur+1);$('nx').onclick=()=>play(cur+1);
['vid','aud'].forEach(id=>$(id).addEventListener('ended',()=>{setP(eps[cur].id,eps[cur].dur,true);if(cur+1<eps.length)play(cur+1);else close()}));
document.addEventListener('keydown',k=>{if(k.key==='Escape'&&$('pl').classList.contains('on'))close()});
setInterval(()=>fetch('/v/'+D.token+'/ping',{method:'POST'}).then(r=>{
  if(r.status===429){media().pause();$('full').style.display='block'}else $('full').style.display='none'}).catch(()=>{}),30000);
draw();
if(D.start){const i=eps.findIndex(e=>e.id===D.start);if(i>=0)play(i)}
</script></body></html>"""

_TAG = re.compile(r"^T\d+E\d+\s*·\s*")


def render(name: str, token: str, series: bool, eps: list[dict], cover: str, now: float,
           extra: dict | None = None) -> str:
    """eps: episódios do feed (como guardados). Devolve o HTML pronto."""
    if series:
        eps = sorted(eps, key=lambda e: (e.get("season", 1), e.get("episode", 0), e["ts"]))
    else:
        eps = sorted(eps, key=lambda e: e["ts"], reverse=True)
    data = {
        "token": token, "series": series,
        "eps": [{"id": e["id"], "src": f"/media/{token}/{e['file']}", "title": _TAG.sub("", e["title"]),
                 "video": e.get("mime", "").startswith("video"), "dur": int(e.get("duration") or 0),
                 "season": e.get("season", 1), "ep": e.get("episode", i + 1),
                 "thumb": f"/thumb/{token}/{e['id']}.jpg", "new": now - e["ts"] < 3 * 86400}
                for i, e in enumerate(eps)],
    }
    data.update(extra or {})  # home, others, save, prog, last, start, feed (página /tv)
    js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (_TPL.replace("__TITLE__", escape(name)).replace("__COVER__", escape(cover, quote=True))
            .replace("__DATA__", js))
