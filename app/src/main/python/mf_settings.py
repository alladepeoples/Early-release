import ast, json, re
from pathlib import Path
from flask import redirect, Blueprint, request, jsonify, abort, Response

STORE = Path.home() / ".mediaforge" / "presets.json"
bp = Blueprint("mfsettings", __name__)

def read_fields(p):
    for n in ast.parse(Path(p).read_text()).body:
        if isinstance(n, ast.Assign) and any(
                getattr(t, "id", "") == "MF_SETTINGS" for t in n.targets):
            return ast.literal_eval(n.value)
    return []

def _load():
    try: return json.loads(STORE.read_text())
    except Exception: return {}

def _save(d):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    t = STORE.with_suffix(".tmp")
    t.write_text(json.dumps(d, indent=2)); t.replace(STORE)

def _path(s):
    p = Path.home() / f"{s}.py"
    if not re.fullmatch(r"[a-z0-9_]+", s) or not p.exists(): abort(404)
    return p

def env_for(values):
    return {k: str(v) for k, v in values.items() if str(v) != ""}

@bp.get("/api/settings/<s>")
def get_all(s):
    d = _load().get(s, {})
    return jsonify(fields=read_fields(_path(s)),
                   presets=d.get("presets", {}), last=d.get("last", {}))

@bp.post("/api/settings/<s>/last")
def set_last(s):
    _path(s); db = _load()
    db.setdefault(s, {})["last"] = request.get_json()
    _save(db); return "", 204

@bp.post("/api/settings/<s>/preset")
def set_preset(s):
    _path(s); j = request.get_json(); db = _load()
    db.setdefault(s, {}).setdefault("presets", {})[j["name"]] = j["values"]
    _save(db); return "", 204

@bp.delete("/api/settings/<s>/preset/<name>")
def del_preset(s, name):
    _path(s); db = _load()
    db.get(s, {}).get("presets", {}).pop(name, None)
    _save(db); return "", 204

PAGE = r"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Settings</title>
<style>body{font:16px sans-serif;margin:12px;background:#121212;color:#eee}
label{display:block;margin:10px 0 2px}input[type=text],select{width:100%;padding:8px;box-sizing:border-box}
button{padding:10px;margin:8px 4px 0 0}</style>
<h3 id=t></h3><select id=p></select><div id=f></div>
<button onclick=sv()>Save preset</button><button onclick=dl()>Delete preset</button><button onclick=run()>▶ Run</button><pre id=out style="white-space:pre-wrap;max-height:50vh;overflow:auto;background:#000;padding:8px;margin-top:12px;font-size:13px"></pre>
<script>
const S=location.pathname.split('/').pop();let D;
const vals=()=>{const o={};document.querySelectorAll('[data-e]').forEach(i=>o[i.dataset.e]=i.type=='checkbox'?(i.checked?'1':'0'):i.value);return o};
async function post(u,b,m){await fetch('/api/settings/'+S+u,{method:m||'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})}
function fill(v){f.innerHTML='';D.fields.forEach(x=>{const val=v[x.env]??x.default;
f.insertAdjacentHTML('beforeend',x.type=='bool'
?`<label><input type=checkbox data-e="${x.env}" ${x.danger?'data-d=1':''} ${val=='1'?'checked':''}> ${x.label}${x.danger?' ⚠':''}</label>`
:x.type=='path'
?`<label>${x.label}</label><div style="display:flex;gap:6px"><input type=text data-e="${x.env}" value="${val}"><button type=button onclick="pick('${x.env}')">📁</button></div>`
:`<label>${x.label}</label><input type=text data-e="${x.env}" value="${val}">`)})}
async function load(){D=await (await fetch('/api/settings/'+S)).json();t.textContent=S;
p.innerHTML='<option value="">Last used</option>'+Object.keys(D.presets).map(n=>`<option>${n}</option>`).join('');
fill(D.last)}
p.onchange=()=>fill(p.value?D.presets[p.value]:D.last);
f.onchange=e=>{if(e.target.dataset.d&&e.target.checked&&!confirm('Really enable this?'))e.target.checked=false;post('/last',vals())};
async function sv(){const n=prompt('Preset name');if(n){await post('/preset',{name:n,values:vals()});await load();p.value=n}}
async function dl(){if(p.value&&confirm('Delete '+p.value+'?')){await post('/preset/'+encodeURIComponent(p.value),{},'DELETE');load()}}
const T={mp3_compressor:'compressor',mp3scan:'scanner',audiobook_split:'audiobook',video_converter:'video',music_organizer:'organizer',amv_convert:'amv'};
let ES=null;
async function run(){
if(document.querySelector('[data-d]:checked')&&!confirm('A dangerous option (like Delete originals) is ON. Run anyway?'))return;
await post('/last',vals());
const r=await (await fetch('/run/'+T[S],{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(vals())})).json();
if(!r.ok){alert(r.error);return}
out.textContent='';if(ES)ES.close();ES=new EventSource('/stream');
ES.onerror=()=>ES.close();
ES.onmessage=e=>{let d=e.data;try{const j=JSON.parse(d);d=typeof j=='string'?j:(j.line||j.data||d)}catch(x){}
if(d=='__DONE__'||d=='__ERROR__'){out.textContent+=(d=='__DONE__'?'\n✓ Done':'\n✗ Error');ES.close();return}
out.textContent+=d+'\n';out.scrollTop=out.scrollHeight}}
let VOLS=[];fetch('/api/storage').then(r=>r.json()).then(j=>VOLS=j.volumes);
const VB=env=>VOLS.map(v=>'<button data-p="'+v[1]+'" onclick="pick(\''+env+'\',this.dataset.p)">'+v[0]+'</button>').join('');
let PK=null;
async function pick(env,path){
const inp=document.querySelector('[data-e="'+env+'"]');
const r=await (await fetch('/browse?mode=folders&path='+encodeURIComponent(path||inp.value||'/storage/emulated/0'))).json();
if(!r.ok){alert(r.error);return}
if(!PK){PK=document.createElement('div');PK.style='position:fixed;inset:0;background:#121212;overflow:auto;padding:12px;z-index:9';document.body.appendChild(PK)}
PK.dataset.cur=r.path;
PK.innerHTML='<b style="word-break:break-all">'+r.path+'</b><div>'+VB(env)+'<button onclick="pickUp(\''+env+'\')">Up</button><button onclick="pickOk(\''+env+'\')">Use this folder</button><button onclick="PK.remove();PK=null">Cancel</button></div>'+r.entries.map(e=>'<div style="padding:12px 4px;border-bottom:1px solid #333" data-p="'+e.path+'" onclick="pick(\''+env+'\',this.dataset.p)">📁 '+e.name+'</div>').join('')}
const pickUp=env=>pick(env,PK.dataset.cur.split('/').slice(0,-1).join('/')||'/');
function pickOk(env){document.querySelector('[data-e="'+env+'"]').value=PK.dataset.cur;PK.remove();PK=null;post('/last',vals())}
load();
</script>"""

import os

@bp.get("/api/storage")
def storage():
    vol = re.compile(r"[0-9A-Za-z]{4}-[0-9A-Za-z]{4}")
    found = set()
    for u in os.environ.get("MF_SD_UUIDS", "").split(","):
        if u.strip():
            found.add("/storage/" + u.strip())
    try:
        home = os.path.expanduser("~/storage")
        for n in os.listdir(home):
            if n.startswith(("external-", "media-")):
                t = os.readlink(os.path.join(home, n)).split("/")
                if len(t) > 2 and t[1] == "storage" and vol.fullmatch(t[2]):
                    found.add("/storage/" + t[2])
    except Exception:
        pass
    try:
        for line in open("/proc/mounts"):
            parts = line.split()
            if len(parts) > 1 and parts[1].startswith("/storage/") and vol.fullmatch(parts[1][9:]):
                found.add(parts[1])
    except Exception:
        pass
    try:
        for n in os.listdir("/storage"):
            if vol.fullmatch(n):
                found.add("/storage/" + n)
    except Exception:
        pass
    out = []
    if os.path.isdir("/storage/emulated/0"):
        out.append(["Internal", "/storage/emulated/0"])
    for f in sorted(found):
        if os.path.isdir(f) and os.access(f, os.R_OK):
            out.append(["SD card (" + f[9:] + ")", f])
    return jsonify(volumes=out)

@bp.get("/settings/<s>")
def page(s):
    _path(s); return redirect("/")
