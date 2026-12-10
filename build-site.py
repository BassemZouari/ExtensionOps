from pathlib import Path,PurePosixPath
import json,subprocess as sp,html,posixpath,urllib.parse,hashlib
from html.parser import HTMLParser
import argparse,shutil,re
ap=argparse.ArgumentParser(description='Build the release-pinned ExtensionOps documentation site')
ap.add_argument('source',type=Path);ap.add_argument('output',type=Path);ap.add_argument('receipt',type=Path)
args=ap.parse_args();q=args.source.resolve();out=args.output.resolve();assert not out.exists() and not args.receipt.exists()
assert q not in out.parents and out not in q.parents
assert sp.check_output(['pandoc','--version']).decode().splitlines()[0]=='pandoc 3.14'
out.mkdir()
rev=sp.check_output(['git','rev-parse','HEAD'],cwd=q).decode().strip()
assert rev=='9e8b6f53a2f6c4ee35ebd08ab5a2ef2547b88e9f'
assert not sp.check_output(['git','status','--porcelain'],cwd=q).strip()
tracked=set(sp.check_output(['git','ls-files'],cwd=q).decode().splitlines())
groups=[('Start here', ['docs/deployment.md', 'docs/installation.md', 'docs/operational-diagnosis.md', 'docs/operations.md', 'SECURITY.md', 'docs/enrollment-guarantees.md']), ('Architecture and reference', ['docs/architecture.md', 'docs/managed-mcp.md', 'docs/release-packaging.md']), ('Experimental and historical', ['docs/application-lifecycle.md', 'docs/legacy-migration.md', 'docs/design-review.md', 'docs/security-review.md', 'docs/stable-release-program.md'])]
labels=['Deployment workflow', 'Side-by-side installation', 'Operational diagnosis', 'Operations and recovery', 'Security and support', 'Isolated enrollment tests', 'Architecture and guarantees', 'Managed deployment MCP', 'Release packaging', 'Experimental lifecycle hooks', 'Legacy migration', 'Historical design review', 'Scoped security review', 'Proposed stable release program']
files=[f for _,fs in groups for f in fs];assert len(files)==len(labels)==14 and set(files)<=tracked
names={f:'guide/'+PurePosixPath(f).stem.lower()+'.html' for f in files}
titles=dict(zip(files,labels))
esc=html.escape
def pandoc(args,content):
 return sp.run(['pandoc',*args],input=content,capture_output=True,check=True,timeout=30).stdout
def walk(x):
 if isinstance(x,dict):
  yield x
  for v in x.values():yield from walk(v)
 elif isinstance(x,list):
  for v in x:yield from walk(v)
class Parse(HTMLParser):
 def __init__(self):super().__init__();self.ids=set();self.links=[];self.words=[]
 def handle_starttag(self,tag,attrs):
  d=dict(attrs)
  if 'id' in d:self.ids.add(d['id'])
  if tag in ('a','img','link','script') and ('href' in d or 'src' in d):self.links.append(d.get('href',d.get('src')))
 def handle_data(self,d):self.words.append(d)
asts={};anchors={}
for f in files:
 ast=json.loads(pandoc(['-f','gfm-raw_html','-t','json'],(q/f).read_bytes()))
 asts[f]=ast
 anchors[f]={x['c'][1][0] for x in walk(ast) if x.get('t')=='Header'}
link_fallback=[]
def remap(f,target):
 p=urllib.parse.urlsplit(target)
 if p.scheme or p.netloc:
  assert p.scheme in ('http','https','mailto'),target
  return target
 if not p.path:
  if p.fragment and urllib.parse.unquote(p.fragment) not in anchors[f]:
   link_fallback.append([f,target,'source anchor'])
   return 'https://github.com/bassemzouari/ExtensionOps/blob/'+rev+'/'+f+target
  return target
 dest=posixpath.normpath(posixpath.join(posixpath.dirname(f),urllib.parse.unquote(p.path)))
 if dest in names and (not p.fragment or urllib.parse.unquote(p.fragment) in anchors[dest]):
  return posixpath.relpath(names[dest],posixpath.dirname(names[f]))+('#'+p.fragment if p.fragment else '')
 if dest in tracked:
  link_fallback.append([f,target,'pinned source'])
  return 'https://github.com/bassemzouari/ExtensionOps/blob/'+rev+'/'+urllib.parse.quote(dest,safe='/')+('#'+p.fragment if p.fragment else '')
 if any(x.startswith(dest.rstrip('/')+'/') for x in tracked):
  return 'https://github.com/bassemzouari/ExtensionOps/tree/'+rev+'/'+urllib.parse.quote(dest,safe='/')
 raise ValueError(f'Unresolved source link: {f} -> {target}')
def href(page,path):return posixpath.relpath(path,posixpath.dirname(page) or '.')
def nav(page):
 return ''.join('<h2>'+esc(g)+'</h2><ul>'+''.join('<li><a '+('aria-current="page" ' if page==names[f] else '')+'href="'+href(page,names[f])+'">'+esc(titles[f])+'</a></li>' for f in fs)+'</ul>' for g,fs in groups)
def shell(page,title,body,outline='',source=''):
 css=href(page,'style.css');js=href(page,'search.js');home=href(page,'index.html')
 return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; script-src \'self\'; img-src \'self\';"><title>'+esc(title)+' · ExtensionOps v0.3.0</title><link rel="stylesheet" href="'+css+'"><script defer src="'+js+'"></script></head><body><a class="skip" href="#content">Skip to content</a><header><a class="brand" href="'+home+'">ExtensionOps<span>DOCUMENTATION</span></a><span class="version">v0.3.0 · release snapshot</span><a href="https://github.com/bassemzouari/ExtensionOps/releases/tag/v0.3.0">Download release</a></header><div class="layout"><aside class="nav"><label for="find">Find a guide</label><input id="find" type="search" placeholder="Search documentation" autocomplete="off"><p id="result-count" role="status" class="result-count" hidden></p><div id="results" hidden></div><details class="navmenu" open><summary>Browse all guides</summary><nav aria-label="Documentation">'+nav(page)+'</nav></details></aside><main id="content" tabindex="-1">'+body+'<footer>Version-pinned source documentation · <a href="'+href(page,'LICENSE.txt')+'">MIT license</a> · '+source+'</footer></main>'+('<aside class="toc" aria-label="On this page">'+outline+'</aside>' if outline else '')+'</div></body></html>'
index=[]
for f in files:
 ast=asts[f]
 for n in walk(ast):
  if n.get('t') in ('Link','Image'):n['c'][-1][0]=remap(f,n['c'][-1][0])
 body=pandoc(['-f','json','-t','html5','--wrap=none'],json.dumps(ast,ensure_ascii=False).encode()).decode('utf-8').replace('\r\n','\n')
 # Keep the native table semantics; focus only scrollable regions.
 assert not re.search(r'\sstyle=|<img\b',body,re.I),'Review new image or inline style against CSP before publishing'
 body=re.sub(r'<pre(?=[\s>])','<pre tabindex="0" role="region" aria-label="Code example"',body)
 body=re.sub(r'<table(?=[\s>])','<div class="table-wrap" tabindex="0" role="region" aria-label="Data table"><table',body)
 body=body.replace('</table>','</table></div>')
 parse=Parse();parse.feed(body)
 headings=[(n['c'][1][0],''.join((' ' if z.get('t') in ('Space','SoftBreak','LineBreak') else z['c'][1] if z.get('t')=='Code' else z.get('c','')) for z in walk(n['c'][2]) if z.get('t') in ('Str','Space','SoftBreak','LineBreak','Code'))) for n in walk(ast) if n.get('t')=='Header' and n['c'][0] in (2,3)]
 outline='<h2>On this page</h2><ul>'+''.join('<li><a href="#'+esc(i)+'">'+esc(t)+'</a></li>' for i,t in headings if i and t)+'</ul>'
 page=names[f];dest=out/page;dest.parent.mkdir(exist_ok=True)
 if f in groups[2][1]:body='<div class="callout"><strong>Scope and status</strong><p>This section records experimental or compatibility-only interfaces, historical reviews, or proposed release gates. Read the status in each source guide; none establishes a stable 1.0 or comprehensive security certification.</p></div>'+body
 source='<a href="https://github.com/bassemzouari/ExtensionOps/blob/'+rev+'/'+f+'">Original source</a>'
 dest.write_text(shell(page,titles[f],body,outline,source),encoding='utf-8',newline='\n')
 index.append({'title':titles[f],'path':page,'text':' '.join(parse.words)})
landing='<div class="eyebrow">VERSIONED DOCUMENTATION / WINDOWS &amp; EDGE</div><h1>Stage deliberately.<br>Verify the running build.</h1><p class="lead">Manage development deployments of unpacked Manifest V3 extensions in Microsoft Edge. Preserve the enrolled identity, stage candidates without activation, and require fresh runtime evidence before committing a deployment.</p><div class="callout"><strong>Scope and guarantees</strong><p>v0.3.0 is a pre-1.0 release. A rollback is verified only when the previous runtime is observed; otherwise recovery evidence is retained. ExtensionOps is not a security boundary between programs running as the same Windows user.</p></div><h2>Start with the release</h2><p><a href="https://github.com/bassemzouari/ExtensionOps/blob/'+rev+'/README.md#quick-start-about-10-minutes">Read the release quick start</a></p><div class="cards">'+''.join('<a href="'+names[f]+'"><strong>'+esc(titles[f])+'</strong><span>'+esc(desc)+'</span></a>' for f,desc in zip(files[:6],['Stage, activate and verify a development build.','Install and switch reviewed releases with rollback.','Interpret structured read-only diagnostic results.','Diagnose failures and retain recovery evidence.','Threat model, limits and private reporting.','Disposable headless Edge enrollment evidence.']))+'</div><h2>Technical reference</h2><p>Explore the architecture, scoped local MCP grants and deterministic packaging. Experimental lifecycle hooks and historical reviews are separated from the supported core.</p><p><a href="https://github.com/bassemzouari/ExtensionOps/tree/'+rev+'">Browse the exact release source on GitHub</a></p>'
(out/'index.html').write_text(shell('index.html','Overview',landing,source='Source '+rev[:12]),encoding='utf-8',newline='\n')
css='''*{box-sizing:border-box}html{color-scheme:light dark;scroll-padding-top:90px}body{margin:0;background:#f8faf8;color:#18342e;font:16px/1.65 "Segoe UI",system-ui,sans-serif}a{color:#275da6;text-underline-offset:3px}a:hover{text-decoration-thickness:2px}header{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:24px;padding:14px 28px;background:#fff;border-bottom:1px solid #d5e0dc;min-height:74px}header>a:last-child{margin-left:auto;font-weight:650}.brand{font-size:23px;font-weight:750;text-decoration:none;color:inherit;line-height:1.15}.brand span{display:block;font-size:10px;letter-spacing:1.7px;font-weight:600;color:#527169}.version{font-size:13px;border:1px solid #cadbd5;padding:3px 9px;border-radius:4px;color:#527169}.layout{max-width:1600px;margin:auto;display:grid;grid-template-columns:255px minmax(0,840px) minmax(150px,220px);gap:30px;padding:28px}.nav,.toc{position:sticky;top:100px;max-height:calc(100vh - 120px);overflow:auto;align-self:start}.nav h2,.toc h2{font-size:12px;letter-spacing:.8px;text-transform:uppercase;margin:24px 0 8px;color:#527169}.nav label{font-size:13px;font-weight:650}.nav input{width:100%;margin-top:5px;border:1px solid #b8ccc5;padding:9px;border-radius:5px;background:transparent;color:inherit;font:inherit}.nav ul,.toc ul{list-style:none;padding:0;margin:0}.nav li a,.toc li a{display:block;padding:5px 9px;text-decoration:none;font-size:14px;line-height:1.4}.nav a[aria-current]{background:#e2eee8;border-left:3px solid #275da6;font-weight:700}.nav a:hover,.toc a:hover{background:#e2eee8}main{min-width:0;background:#fff;border:1px solid #dbe5e1;border-radius:9px;padding:38px;overflow-wrap:anywhere}h1{font-size:clamp(30px,4vw,47px);letter-spacing:-1.6px;line-height:1.12;margin:14px 0 24px}h2{font-size:25px;line-height:1.25;margin-top:38px}h3{font-size:20px;line-height:1.3}.eyebrow{font-size:12px;letter-spacing:1.2px;font-weight:700;color:#275da6}.lead{font-size:20px;color:#405f56}.callout{border-left:4px solid #3568ad;background:#eef5f1;padding:16px 20px;margin:26px 0}.callout p{margin:6px 0 0}.cards{display:grid;grid-template-columns:1fr 1fr;gap:13px}.cards a{display:flex;flex-direction:column;border:1px solid #cdded6;border-radius:6px;padding:17px;text-decoration:none}.cards a span{color:#405f56;font-size:14px;margin-top:6px}.cards a:hover{background:#eef5f1}pre{background:#14262b;color:#e5f1ed;overflow:auto;padding:16px;border-radius:6px;max-width:100%;white-space:pre}code{font:0.9em Consolas,monospace}p code,li code,td code{background:#e9f1ed;padding:1px 3px;border-radius:3px}.table-wrap{max-width:100%;overflow:auto}table{border-collapse:collapse;font-size:14px}th,td{text-align:left;vertical-align:top;padding:9px;border:1px solid #d5e0dc}th{background:#eef5f1}img{max-width:100%}footer{margin-top:42px;padding-top:18px;border-top:1px solid #d5e0dc;font-size:13px;color:#527169}.skip{position:absolute;left:-9999px}.skip:focus{left:10px;top:10px;background:#fff;color:#275da6;z-index:5;padding:8px}#results a{display:block;font-size:14px;padding:5px}a:focus-visible,input:focus-visible{outline:2px solid #275da6;outline-offset:3px}@media(max-width:1100px){.layout{grid-template-columns:220px minmax(0,1fr);gap:20px}.toc{display:none}}@media(max-width:720px){header{position:static;padding:13px 15px;flex-wrap:wrap;gap:8px}header>a:last-child{margin-left:0}.layout{display:block;padding:12px}.nav{position:static;max-height:none;margin-bottom:16px}.nav nav{display:grid;grid-template-columns:1fr 1fr;gap:5px}.nav h2{grid-column:1/-1}.nav li a{padding:3px}.nav nav ul{grid-column:1/-1;columns:2}main{padding:20px}.cards{grid-template-columns:1fr}h1{font-size:34px}}@media(prefers-color-scheme:dark){body{background:#111e21;color:#e3efea}header,main{background:#1b2b2e;border-color:#3a5050}.brand{color:#e3efea}a,.eyebrow{color:#a9ccff}.version,.nav h2,.toc h2,footer,.brand span{color:#a9c5bd}.nav input,.version{border-color:#506763}.nav a[aria-current],.nav a:hover,.toc a:hover,.callout,.cards a:hover,th,p code,li code,td code{background:#2b423f}.lead,.cards a span{color:#c0d3cb}.cards a,td,th,footer{border-color:#405753}}'''
css += '''[hidden]{display:none!important}.navmenu>summary{cursor:pointer;font-size:14px;font-weight:650;margin-top:12px;padding:8px 0}@media(min-width:721px){.navmenu>summary{display:none}}'''
css += '''pre:focus-visible,.table-wrap:focus-visible{outline:2px solid #275da6;outline-offset:3px}'''
css += '''summary:focus-visible{outline:2px solid #275da6;outline-offset:3px}@media(prefers-color-scheme:dark){.nav a[aria-current]{border-left-color:#a9ccff}a:focus-visible,input:focus-visible,summary:focus-visible,pre:focus-visible,.table-wrap:focus-visible{outline-color:#a9ccff}}@media(max-width:720px){.nav nav{display:block}.nav nav ul{columns:auto;display:grid;grid-template-columns:1fr 1fr;gap:4px 10px}.nav li a{padding:6px 4px}}.table-wrap table{overflow-wrap:normal}'''
(out/'style.css').write_text(css,encoding='utf-8',newline='\n')
# Search is local, static and uses textContent; no telemetry or network.
js='const index='+json.dumps(index,ensure_ascii=True,separators=(',',':'))+';const input=document.getElementById("find"),results=document.getElementById("results"),nav=document.querySelector(".navmenu"),mq=matchMedia("(max-width:720px)");nav.open=!mq.matches;mq.addEventListener("change",()=>nav.open=!mq.matches);const root=new URL(document.querySelector("script[src]").src);const regions=[...document.querySelectorAll("pre,.table-wrap")];const updateRegions=()=>regions.forEach(e=>e.tabIndex=e.scrollWidth>e.clientWidth+1||e.scrollHeight>e.clientHeight+1?0:-1);updateRegions();new ResizeObserver(updateRegions).observe(document.querySelector("main"));document.fonts.ready.then(updateRegions);input.addEventListener("input",()=>{const q=input.value.trim().toLowerCase();results.replaceChildren();results.hidden=!q;nav.hidden=!!q;document.getElementById("result-count").hidden=!q;if(!q)return;const hits=index.filter(x=>(x.title+" "+x.text).toLowerCase().includes(q));const msg=document.getElementById("result-count");msg.hidden=false;msg.textContent=hits.length+" matching guides";for(const h of hits){const a=document.createElement("a");a.href=new URL(h.path,root);a.textContent=h.title;results.append(a)}});'
(out/'search.js').write_text(js,encoding='utf-8',newline='\n')
(out/'LICENSE.txt').write_bytes((q/'LICENSE').read_bytes().rstrip(b'\r\n')+b'\n')
(out/'.nojekyll').write_bytes(b'')
# Validate local targets and anchors across the generated site.
parsed={}
for f in out.rglob('*.html'):
 p=Parse();p.feed(f.read_text(encoding='utf-8'));parsed[f.relative_to(out).as_posix()]=p
count=0
for page,p in parsed.items():
 for url in p.links:
  u=urllib.parse.urlsplit(url)
  if u.scheme or u.netloc:continue
  t=posixpath.normpath(posixpath.join(posixpath.dirname(page),u.path)) if u.path else page
  assert (out/t).is_file(),(page,url)
  if u.fragment:assert t in parsed and urllib.parse.unquote(u.fragment) in parsed[t].ids,(page,url)
  count+=1
e={'release':'v0.3.0','source_commit':rev,'pages':len(parsed),'local_links_checked':count,'source_link_fallbacks':link_fallback,'sha256':{f.relative_to(out).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() for f in out.rglob('*') if f.is_file()},'scope':'release-pinned static deployment candidate; no deployment; original release guides with explicit historical notices; search index embedded locally'}
args.receipt.write_text(json.dumps(e,indent=2),encoding='utf-8',newline='\n')
print('Built',len(parsed),'pages;',count,'local links verified;',len(link_fallback),'pinned source links',flush=True)
