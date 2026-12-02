/* PROJECT BLACKWALL // AD ANALYZER — frontend */
const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => Array.from(r.querySelectorAll(s));
const fmtTs = ts => ts ? new Date(ts*1000).toLocaleTimeString('ru-RU', {hour12:false}) : '-';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const api = async (url, opt={}) => {
  const r = await fetch(url, {headers:{'Content-Type':'application/json', ...(opt.headers||{})}, ...opt});
  const t = await r.text();
  let j; try { j = JSON.parse(t); } catch { j = {ok:false, error:t}; }
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};
const state = {streams:[], findings:[], selected:null, stats:{}};

function setView(name){
  $$('.view').forEach(v => v.classList.add('hidden'));
  $(`#view-${name}`)?.classList.remove('hidden');
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view===name));
  if (name==='streams') loadStreams();
  if (name==='findings') loadFindings();
  if (name==='diff') loadDiff();
  if (name==='timeline') loadTimeline();
  if (name==='rules') loadRules();
  if (name==='intel') loadIntel();
  if (name==='ingest') loadCapture();
}
$$('.nav-item').forEach(b => b.addEventListener('click', () => setView(b.dataset.view)));
$$('[data-goto]').forEach(b => b.addEventListener('click', () => setView(b.dataset.goto)));

function tickClock(){
  $('#clockPill').textContent = new Date().toLocaleTimeString('ru-RU',{hour12:false}) + ' MSK-ish';
}
setInterval(tickClock,1000); tickClock();

async function loadStats(){
  const j = await api('/api/stats');
  state.stats = j.stats || {};
  const cfg = j.config || {};
  const port = cfg.listen_port || 8088;
  $('#sshCmd').textContent = `ssh -L ${port}:127.0.0.1:${port} user@vulnbox`;
  const cards = [
    ['streams','STREAMS','всего потоков', ''],
    ['packets','PACKETS','захвачено событий', ''],
    ['findings','FINDINGS','все находки', 'warn'],
    ['flag_out','FLAG OUTBOUND','критические утечки', 'danger'],
    ['flag_id_hits','FLAG_ID HITS','совпадений трекера', 'warn'],
    ['rule_hits','RULE HITS','dry-run попаданий', ''],
  ];
  $('#statsCards').innerHTML = cards.map(([k,l,h,c]) => `
    <div class="stat ${c}"><div class="label">${l}</div><div class="value">${esc(state.stats[k] ?? 0)}</div><div class="hint">${h}</div></div>
  `).join('');
}

function roleBadge(srcRole,dstRole){
  const r = (srcRole==='checker'||dstRole==='checker') ? 'checker' :
            (srcRole==='team'||dstRole==='team') ? 'team' :
            (srcRole==='external'||dstRole==='external') ? 'external' : (srcRole||dstRole||'unknown');
  return r;
}

async function loadStreams(){
  const q = $('#streamSearch').value.trim();
  const status = $('#streamStatus').value;
  const role = $('#streamRole').value;
  const qs = new URLSearchParams({q,status,role,limit:'150'}).toString();
  const j = await api('/api/streams?'+qs);
  state.streams = j.streams || [];
  const tb = $('#streamsTable tbody');
  tb.innerHTML = state.streams.map(s => {
    const role = roleBadge(s.src_role,s.dst_role);
    const active = state.selected===s.id ? 'active':'';
    return `<tr class="${active}" data-id="${s.id}">
      <td>${s.id}</td><td>${s.tick||'-'}</td><td>${esc(s.proto)}</td>
      <td>${esc(s.src_ip)}:${esc(s.src_port)}</td><td>${esc(s.dst_ip)}:${esc(s.dst_port)}</td>
      <td>${esc(role)}</td><td>${s.packets}</td><td>${(s.flags_out||0)+(s.flags_in||0)}</td>
      <td>${esc(s.status)}</td><td>${esc((s.summary||'').slice(0,90))}</td>
    </tr>`;
  }).join('') || `<tr><td colspan="10" class="muted">Нет потоков. Загрузи pcap/лог во вкладке INGEST.</td></tr>`;
  $$('#streamsTable tbody tr[data-id]').forEach(tr => tr.addEventListener('click', () => openStream(+tr.dataset.id)));
}
$('#streamSearch').addEventListener('input', debounce(loadStreams, 250));
$('#streamStatus').addEventListener('change', loadStreams);
$('#streamRole').addEventListener('change', loadStreams);

async function loadDash(){
  await loadStats();
  const f = await api('/api/findings');
  state.findings = f.findings || [];
  $('#findingsCount').textContent = `${state.findings.length} total`;
  $('#dashFindings tbody').innerHTML = state.findings.slice(0,12).map(x => `
    <tr><td>${fmtTs(x.ts)}</td><td>${esc(x.kind)}</td><td>${esc(x.severity)}</td><td>${esc(x.src_ip)}</td><td>${esc(x.dst_ip)}</td><td>${esc((x.detail||'').slice(0,120))}</td></tr>
  `).join('') || `<tr><td colspan="6" class="muted">Пока чисто.</td></tr>`;
  const s = await api('/api/streams?limit=12');
  $('#dashStreams tbody').innerHTML = (s.streams||[]).map(x => `
    <tr data-goto-stream="${x.id}"><td>${x.tick||'-'}</td><td>${esc(x.proto)}</td><td>${esc(x.src_ip)}</td><td>${esc(x.dst_ip)}</td><td>${esc(roleBadge(x.src_role,x.dst_role))}</td><td>${(x.flags_out||0)+(x.flags_in||0)}</td><td>${esc((x.summary||'').slice(0,80))}</td></tr>
  `).join('') || `<tr><td colspan="7" class="muted">Нет данных.</td></tr>`;
  $$('#dashStreams [data-goto-stream]').forEach(tr => tr.addEventListener('click', () => { setView('streams'); openStream(+tr.dataset.gotoStream); }));
}

async function loadFindings(){
  const j = await api('/api/findings');
  $('#findingsTable tbody').innerHTML = (j.findings||[]).map(x => `
    <tr data-stream="${x.stream_id||''}"><td>${x.id}</td><td>${fmtTs(x.ts)}</td><td>${x.tick||'-'}</td><td>${esc(x.kind)}</td><td>${esc(x.severity)}</td><td>${esc(x.src_ip)}</td><td>${esc(x.dst_ip)}</td><td>${esc(x.detail||'')}</td></tr>
  `).join('') || `<tr><td colspan="8" class="muted">Находок нет.</td></tr>`;
  $$('#findingsTable tbody tr[data-stream]').forEach(tr => tr.addEventListener('click', () => {
    const sid = +tr.dataset.stream; if (sid) { setView('streams'); openStream(sid); }
  }));
}

async function loadDiff(){
  const j = await api('/api/diff');
  $('#diffCounts').textContent = `checker ${j.counts?.checker||0} // team ${j.counts?.team||0} // team-only ${j.counts?.team_only||0}`;
  $('#teamOnly').innerHTML = (j.team_only||[]).map(x => `<div class="mt8"><span class="tag">NEW</span> ${esc(x)}</div>`).join('') || `<div class="muted small">Team-only endpoints не найдены.</div>`;
  $('#checkerBaseline').innerHTML = (j.checker_endpoints||[]).slice(0,120).map(x => `<div class="mt8 muted small">${esc(x)}</div>`).join('') || `<div class="muted small">Нет запросов чекера.</div>`;
}

async function loadIntel(){
  const j = await api('/api/flag_ids');
  $('#flagIdCount').textContent = `${(j.flag_ids||[]).length} tracked`;
  $('#flagIdsTable tbody').innerHTML = (j.flag_ids||[]).map(f => `
    <tr><td>${f.id}</td><td><code>${esc(f.flag_id)}</code></td><td>${esc(f.service||'')}</td><td>${fmtTs(f.ts)}</td></tr>
  `).join('') || `<tr><td colspan="4" class="muted">Нет отслеживаемых flag_id.</td></tr>`;
  const n = await api('/api/notifications');
  $('#notifChannels').textContent = (n.channels||[]).length ? n.channels.join(' / ') : 'disabled';
  $('#notifStatus').textContent = `channels: ${(n.channels||[]).join(', ') || '—'}\npending critical/warn: ${n.pending||0}`;
}

async function loadTimeline(){
  const j = await api('/api/timeline');
  const ticks = j.ticks || [];
  const max = Math.max(1, ...ticks.map(t => t.packets||0));
  $('#timelineChart').innerHTML = ticks.map(t => {
    const pct = Math.round(((t.packets||0)/max)*100);
    const leak = (j.leaks||[]).find(l => l.tick===t.tick);
    return `<div class="tick">
      <div class="n">TICK ${t.tick}</div>
      <div class="b"><i style="width:${pct}%"></i></div>
      <div class="d">packets: ${t.packets||0}</div>
      <div class="d">flag pkts: ${t.flag_packets||0}</div>
      <div class="d" style="color:${leak?'#ff9c95':'#8f8880'}">leaks: ${leak?leak.c:0}</div>
    </div>`;
  }).join('') || `<div class="muted">Нет данных по тикам. Нужны пакеты с tick>0.</div>`;
}

async function loadRules(){
  const j = await api('/api/rules');
  $('#rulesTable tbody').innerHTML = (j.rules||[]).map(r => `
    <tr><td>${r.id}</td><td>${esc(r.name)}</td><td>${esc(r.kind)}</td><td>${esc((r.pattern||'').slice(0,80))}</td><td>${esc(r.action)}</td><td>${r.enabled?'yes':'no'}</td></tr>
  `).join('') || `<tr><td colspan="6" class="muted">Правил нет.</td></tr>`;
}

async function openStream(id){
  state.selected = id;
  $$('#streamsTable tbody tr').forEach(tr => tr.classList.toggle('active', +tr.dataset.id===id));
  const j = await api(`/api/streams/${id}`);
  const s = j.stream, pkts = j.packets || [], notes = j.notes || [], asm = j.reassembly || {};
  const tpl = $('#streamDetailTpl').content.cloneNode(true);
  tpl.querySelector('#dTitle').textContent = `#${s.id} ${s.summary || s.stream_key || ''}`;
  tpl.querySelector('#dMeta').textContent = `${s.proto} ${s.src_ip}:${s.src_port} -> ${s.dst_ip}:${s.dst_port} | roles ${s.src_role}->${s.dst_role} | tick ${s.tick||'-'} | flags out/in ${s.flags_out||0}/${s.flags_in||0}`;
  const stSel = tpl.querySelector('#dStatus'); stSel.value = s.status || 'new';
  tpl.querySelector('#dSaveStatus').addEventListener('click', async () => {
    await api('/api/streams/tag', {method:'POST', body:JSON.stringify({stream_id:id, status:stSel.value})});
    await loadStreams();
  });
  tpl.querySelector('#dExportReq').addEventListener('click', () => window.open(`/api/export/${id}?fmt=python_requests`, '_blank'));
  tpl.querySelector('#dExportPwn').addEventListener('click', () => window.open(`/api/export/${id}?fmt=pwntools`, '_blank'));
  tpl.querySelector('#dExportRaw').addEventListener('click', () => window.open(`/api/export/${id}?fmt=raw`, '_blank'));
  tpl.querySelector('#dReplay').addEventListener('click', async () => {
    const target = prompt('Replay target IP (только свои/lab/разрешённые цели):', s.dst_ip || '');
    if (!target) return;
    const port = prompt('Port:', String(s.dst_port || 0));
    if (!port) return;
    try {
      const r = await api('/api/replay', {method:'POST', body:JSON.stringify({stream_id:id, target, port:+port})});
      const box = tpl.querySelector('#dFollow');
      box.textContent = `>>> REPLAY ${target}:${port}\nreceived=${r.received}B elapsed=${r.elapsed}s\n\n${r.response_text||''}`;
    } catch (e) {
      alert(e.message);
    }
  });

  const followBox = tpl.querySelector('#dFollow');
  const renderFollow = (mode) => {
    if (mode === 'conversation') {
      followBox.textContent = (asm.conversation || 'Нет данных reassembly.')
        .replace(/^===== C2S >>>/gm, '<C2S>').replace(/^===== <<< S2C/gm, '<S2C>');
    } else if (mode === 'c2s' || mode === 's2c') {
      const part = asm[mode] || {};
      followBox.textContent = `bytes=${part.len||0} gaps=${part.gaps||0} segments=${part.segments||0}\n\n` + (part.text || '(binary — смотри HEX/BASE64)');
    } else if (mode === 'hex') {
      followBox.textContent = `CLIENT → SERVER\n${(asm.c2s||{}).hex||''}\n\nSERVER → CLIENT\n${(asm.s2c||{}).hex||''}`;
    } else if (mode === 'base64') {
      followBox.textContent = `CLIENT → SERVER\n${(asm.c2s||{}).b64||''}\n\nSERVER → CLIENT\n${(asm.s2c||{}).b64||''}`;
    } else if (mode === 'http') {
      followBox.textContent = (asm.messages || []).map(m => {
        if (m.type === 'request') return `>>> ${m.method} ${m.path}`;
        return `<<< HTTP ${m.status} ${m.reason||''}\n${(m.body_text||'').slice(0,4000)}`;
      }).join('\n\n') || 'HTTP-сообщений не найдено.';
    }
  };
  tpl.querySelectorAll('[data-follow]').forEach(b => b.addEventListener('click', () => renderFollow(b.dataset.follow)));
  renderFollow('conversation');
  const pktBox = tpl.querySelector('#dPackets');
  pktBox.innerHTML = pkts.map(p => {
    const flags = (p.flags||[]).map(f=>`<span class="tag flag">FLAG ${esc(f)}</span>`).join(' ');
    const http = p.http || {};
    const httpLine = http.method ? `${http.method} ${http.path||''}` : (http.status ? `HTTP ${http.status}` : '');
    return `<div class="pkt">
      <div class="pkt-head">
        <span class="tag ${p.direction==='c2s'?'c2s':'s2c'}">${esc(p.direction||'pkt')}</span>
        <span>${fmtTs(p.ts)}</span>
        <span>${esc(p.src_ip)}:${esc(p.src_port)} → ${esc(p.dst_ip)}:${esc(p.dst_port)}</span>
        <span>${esc(httpLine)}</span>
        ${flags}
      </div>
      <div class="pkt-views">
        <div><div class="muted small">TEXT / DECODED</div><textarea readonly>${esc((p.decoded?.text || p.payload_text || '').slice(0,12000))}</textarea></div>
        <div><div class="muted small">HEX / ASCII</div><pre>${esc(p.hex||'')}\n\n${esc(p.ascii||'')}</pre></div>
      </div>
      <div class="pkt-meta">${esc(JSON.stringify({http:p.http||{}, decoded_views:p.decoded?.views||{}, enc:p.decoded?.encodings||[]}).slice(0,500))}</div>
    </div>`;
  }).join('') || `<div class="muted">Нет пакетов.</div>`;

  const notesBox = tpl.querySelector('#dNotes');
  const renderNotes = (arr) => notesBox.innerHTML = arr.map(n => `<div class="note"><div class="meta">${fmtTs(n.ts)} // ${esc(n.author)}</div><div>${esc(n.text)}</div></div>`).join('') || `<div class="muted small">Комментариев нет.</div>`;
  renderNotes(notes);
  tpl.querySelector('#dAddNote').addEventListener('click', async () => {
    const text = tpl.querySelector('#dNoteText').value.trim();
    if (!text) return;
    await api('/api/notes', {method:'POST', body:JSON.stringify({stream_id:id, author:'analyst', text})});
    tpl.querySelector('#dNoteText').value='';
    const j2 = await api(`/api/streams/${id}`);
    renderNotes(j2.notes||[]);
  });

  const box = $('#streamDetail');
  box.innerHTML = ''; box.appendChild(tpl);
}

async function loadCapture(){
  try {
    const j = await api('/api/capture');
    const c = j.capture || {};
    $('#capStatus').textContent = `running: ${c.running ? 'YES' : 'no'} | pid: ${c.pid || '-'} | dir: ${c.pcap_dir || '-'}\ncmd: ${c.cmd || '-'}\ningested: ${(c.ingested||[]).slice(-3).join(', ') || '-'}${c.error ? '\nerror: ' + c.error : ''}`;
  } catch (e) { $('#capStatus').textContent = e.message; }
}
async function uploadFile(file){
  if (!file) return;
  $('#ingestStatus').textContent = `uploading ${file.name}...`;
  const buf = await file.arrayBuffer();
  const r = await fetch('/api/upload', {method:'POST', headers:{'X-Filename':file.name, 'Content-Type':'application/octet-stream'}, body:buf});
  const j = await r.json();
  if (!r.ok) throw new Error(j.error||'upload failed');
  $('#ingestStatus').textContent = `ok: ${file.name} -> ${JSON.stringify(j.result)}`;
  await refreshAll();
}
async function ingestPath(path){
  if (!path) return;
  $('#ingestStatus').textContent = `ingesting ${path}...`;
  const j = await api('/api/ingest_path', {method:'POST', body:JSON.stringify({path})});
  $('#ingestStatus').textContent = `ok: ${JSON.stringify(j.result)}`;
  await refreshAll();
}

$('#uploadBtn').addEventListener('click', () => uploadFile($('#fileInput').files[0]).catch(e=>$('#ingestStatus').textContent=e.message));
$('#uploadBtn2').addEventListener('click', () => uploadFile($('#fileInput2').files[0]).catch(e=>$('#ingestStatus').textContent=e.message));
$('#pathBtn').addEventListener('click', () => ingestPath($('#pathInput').value.trim()).catch(e=>$('#ingestStatus').textContent=e.message));
$('#pathBtn2').addEventListener('click', () => ingestPath($('#pathInput2').value.trim()).catch(e=>$('#ingestStatus').textContent=e.message));
$('#refreshBtn').addEventListener('click', () => refreshAll());
$('#capStart')?.addEventListener('click', async () => { await api('/api/capture/start', {method:'POST', body:'{}'}); await loadCapture(); });
$('#capStop')?.addEventListener('click', async () => { await api('/api/capture/stop', {method:'POST', body:'{}'}); await loadCapture(); });
$('#capScan')?.addEventListener('click', async () => { const j = await api('/api/capture/scan', {method:'POST', body:'{}'}); alert(JSON.stringify(j.result, null, 2)); await loadCapture(); await refreshAll(); });
setInterval(() => { if (!$('#view-ingest')?.classList.contains('hidden')) loadCapture(); }, 8000);

$('#testRuleBtn').addEventListener('click', async () => {
  const kind = $('#ruleKind').value, pattern = $('#rulePattern').value.trim();
  const j = await api('/api/rules/test', {method:'POST', body:JSON.stringify({kind,pattern})});
  $('#ruleMatches').innerHTML = `<div class="muted small">${esc(j.warning||'')}</div><div class="mt8">matches: ${j.count}</div>` +
    (j.matches||[]).slice(0,30).map(m=>`<div class="mt8"><span class="tag">pkt ${m.packet_id}</span> <span class="tag">stream ${m.stream_id}</span> <span class="muted small">${esc(m.src_ip)}→${esc(m.dst_ip)} ${fmtTs(m.ts)}</span></div>`).join('');
});
$('#saveRuleBtn').addEventListener('click', async () => {
  const name=$('#ruleName').value.trim()||'rule', kind=$('#ruleKind').value, pattern=$('#rulePattern').value.trim();
  const j = await api('/api/rules', {method:'POST', body:JSON.stringify({name,kind,pattern})});
  $('#ruleMatches').innerHTML = `<div class="muted small">${esc(j.warning||'saved')}</div><div class="mt8">scan matches: ${j.scan?.count||0}</div>`;
  await loadRules();
});

$('#flagIdAdd')?.addEventListener('click', async () => {
  const flag_id=$('#flagIdInput').value.trim(), service=$('#flagIdService').value.trim();
  if (!flag_id) return;
  await api('/api/flag_ids', {method:'POST', body:JSON.stringify({flag_id, service})});
  $('#flagIdInput').value=''; $('#flagIdService').value='';
  await loadIntel();
});
$('#flagIdRefresh')?.addEventListener('click', () => loadIntel());
$('#notifTest')?.addEventListener('click', async () => {
  const j = await api('/api/notifications/test', {method:'POST', body:'{}'});
  $('#notifStatus').textContent = JSON.stringify(j.result, null, 2);
  await loadIntel();
});

function debounce(fn,ms){ let t; return (...a)=>{ clearTimeout(t); t=setTimeout(()=>fn(...a),ms); }; }
async function refreshAll(){
  try { await loadDash(); if (!$('#view-streams').classList.contains('hidden')) await loadStreams(); } catch(e){ console.error(e); }
}
refreshAll();
setInterval(refreshAll, 10000);
