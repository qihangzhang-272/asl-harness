import React, { useContext, useEffect, useRef, useState } from 'react';
import { FileText, FolderOpen, Code, Save, Search, Puzzle, RotateCw,History } from 'lucide-react';
import Markdown from '../../packages/asl-canvas/src/Markdown.jsx';
import MermaidView from '../../packages/asl-canvas/src/MermaidView.jsx';
import PanelResize from './PanelResize.jsx';
import {diagramsIn,outlineFor} from '../../packages/asl-canvas/src/mermaid-document.mjs';
import {useLeaveGuard} from './EditorPage.jsx';
import {useViewState,useScrollMemory} from './useViewState.jsx';
import SkillRelationships,{LibraryContext,ChangeImpact} from './SkillRelationships.jsx';
import FileHistory from './FileHistory.jsx';
export default function SkillFiles({ item, Dialog, readFile, saveFile, onClose, readOnly, embedded=false, initialFile }) {
  const context=useContext(LibraryContext);
  const [preview,setPreview]=useState(null);
  const [savedImpact,setSavedImpact]=useState(null);
  const [historyNotice,setHistoryNotice]=useState('');
  const [showHistory,setShowHistory]=useState(false);
  const [data, setData] = useState(null);
  const key=`file:${item.path||item.source||''}:${item.id}`;
  const [file, setFile] = useViewState(key,'SKILL.md');
  useEffect(()=>{if(initialFile)setFile(initialFile);},[initialFile]);
  const rendered=useRef(null);
  const [document, setDocument] = useState(''), [editing, setEditing] = useState(false);
  const [error, setError] = useState(''), [query, setQuery] = useState(''), [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [retry, setRetry] = useState(0);
  const refreshRead=useRef(false);
  const readContext=useRef(null);
  useEffect(()=>{
    const discard=()=>{refreshRead.current=true;setRetry(n=>n+1);};
    window.document.addEventListener('asl:discard-drafts',discard);
    return()=>window.document.removeEventListener('asl:discard-drafts',discard);
  },[]);
  const dirty = data?.document != null && document.replaceAll('\r\n','\n') !== data.document.replaceAll('\r\n','\n');
  const leave=useLeaveGuard(dirty,saving,embedded?'.skill-canvas-panel':'.editor-page');
  useScrollMemory(`${key}:${file}`,rendered,!!data&&!editing&&!busy);
  useEffect(() => {
    let active = true;
    const context=`${key}:${file}`;
    setBusy(true); setError('');
    if(readContext.current!==context)setData(null);
    readContext.current=context;
    const refresh=refreshRead.current;refreshRead.current=false;
    readFile(file,refresh).then(result => { if (active) { setData(result); setDocument(result.document || ''); setEditing(false); } })
      .catch(e => { if (active) {if(file!=='SKILL.md'&&/不在当前包|文件不在/.test(e.message))setFile('SKILL.md');else setError(e.message);} }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [file,key,item.fingerprint,retry]);
  function edit(){if(!readOnly&&!busy&&data?.document!=null)setEditing(true);}
  const groups = [...new Set((data?.files || []).map(f => f.group))];
  return <Dialog title={item.title} onClose={() => leave(onClose)} wide>
    <div className="skill-context-bar"><SkillRelationships item={item} leave={leave}/>
    {context&&Array.isArray(item.usedBy)&&<div className="skill-context-actions"><button aria-expanded={showHistory} onClick={()=>setShowHistory(value=>!value)}><History size={14}/>改过什么</button>{item.source&&<button onClick={()=>leave(()=>setFile('SOURCE.md'))}>来源记录</button>}{!readOnly&&<button onClick={()=>leave(()=>context.onUpdate(item))}>比较来源版本</button>}</div>}</div>
    {showHistory&&context&&<FileHistory key={file} workspace={context.workspace} api={context.api} file={`skills/${item.id}/${file}`} onClose={()=>setShowHistory(false)}/>}
    {!embedded&&<div className="package-summary"><Puzzle size={18}/><span>{data?.files.length ?? item.fileCount} 个文件 · 完整技能包</span><small>{item.requires.length ? `依赖 ${item.requires.join('、')}` : '未声明其他技能依赖'}</small></div>}
    <div className="file-workbench">
      <aside className="package-sidebar"><nav className="package-tree" aria-label="技能文件架构">
        <div className="search"><Search size={14}/><input aria-label="搜索技能文件" placeholder="查找文件" value={query} onChange={e=>setQuery(e.target.value)}/></div>
        {groups.map(group => <details key={group} open><summary title={group}><FolderOpen size={14}/><span>{group}</span><small>{data.files.filter(f=>f.group===group).length}</small></summary>
          {data.files.filter(f=>f.group===group && f.path.toLowerCase().includes(query.toLowerCase())).map(entry=><button key={entry.path} disabled={busy} className={file===entry.path?'active':''} title={entry.path}
            onClick={()=>{if(file!==entry.path)leave(()=>setFile(entry.path));}}><FileText size={13}/><span>{entry.path.includes('/') ? entry.path.slice(entry.path.indexOf('/')+1) : entry.path}</span></button>)}
        </details>)}
      </nav><PanelResize name="skill-files" label="调整技能文件目录宽度" initial={220} min={140} max={360}/></aside>
      <section className="package-document" onDoubleClick={event=>{if(!event.target.closest('button,a,input,textarea,.mermaid-viewport'))edit();}}>
        <header><span title={file}>{file}</span><div className="tabs"><button aria-label="重新读取文件" title="重新读取文件" disabled={busy} onClick={()=>leave(()=>{refreshRead.current=true;setRetry(n=>n+1);})}><RotateCw size={14}/></button><button disabled={busy} className={!editing?'active':''} onClick={()=>setEditing(false)}>预览</button><button disabled={readOnly || data?.document == null || busy} className={editing?'active':''} onClick={()=>setEditing(true)}><Code size={14}/>编辑</button></div></header>
        {!data&&!error ? <p className="muted">正在读取文件…</p> : !data ? <div role="alert"><p className="error-text">{error}</p><button onClick={()=>setRetry(value=>value+1)}>重新读取</button></div> : data.document == null ? <p className="inline-note">此文件为二进制或超过 1 MB，保留在完整技能包中；请使用本地编辑器处理。</p> : editing ?
          <textarea aria-label="文件内容" className="package-code" spellCheck={false} readOnly={saving} value={document} onChange={e=>{setDocument(e.target.value);setPreview(null);}}/> :
          /\.md$/i.test(file) ? <div ref={rendered} className="package-rendered">{file==='SKILL.md'&&!diagramsIn(document).length&&outlineFor(document)&&<details className="diagram-outline"><summary>文档结构</summary><MermaidView source={outlineFor(document)}/></details>}<Markdown text={document} onFile={relative=>{
            const parts=file.split('/').slice(0,-1);
            for(const part of relative.split('/')){if(part==='..')parts.pop();else if(part!=='.'&&part)parts.push(part);}
            const target=parts.join('/');
            if(data.files.some(f=>f.path===target))leave(()=>setFile(target));
          }}/></div> : /\.(mmd|mermaid)$/i.test(file)?<MermaidView source={document}/>:<pre ref={rendered} className="package-preview">{document}</pre>}
      </section>
    </div>
    {error && data && <p role="alert" className="error-text">{error}</p>}
    {preview&&<section className="file-save-preview" aria-label="保存影响预览"><h3>保存前，确认影响</h3><p>将修改 {file}，所有使用这份能力的模式都会读到新内容。</p><ChangeImpact modes={preview.report.affectedModes}/><div className="heading-actions"><button disabled={saving} onClick={()=>setPreview(null)}>继续编辑</button><button className="primary" disabled={saving} onClick={async()=>{
      setBusy(true);setSaving(true);setError('');
      try{const saved=await saveFile(preview.request);setSavedImpact(preview.report.affectedModes);setHistoryNotice(['recorded','unchanged'].includes(saved?.history?.status)?'这次正文修改已留下版本记录。':'内容已保存，本次未能留下正文版本记录。');setPreview(null);const result=await readFile(file,true);setData(result);setDocument(result.document||'');setEditing(false);}
      catch(error){setError(error.message);}finally{setBusy(false);setSaving(false);}
    }}>确认保存更改</button></div></section>}
    {savedImpact&&<section className="file-save-preview" role="status"><h3>能力已保存</h3><p>{historyNotice}</p><ChangeImpact modes={savedImpact} onNavigate={leave}/></section>}
    <div className="dialog-actions">{!embedded&&<span className="muted">{readOnly?'仅供阅读 · 不会执行脚本':`${dirty ? '有未保存修改' : '直接对应本地文件'} · 保存不会执行脚本`}</span>}<button disabled={busy} onClick={()=>leave(onClose)}>关闭</button>{!readOnly&&<button className="primary" disabled={!dirty || busy} onClick={async()=>{
      setBusy(true); setSaving(true); setError('');
      try { const request={operation:'skill.file.save',id:item.id,file,document,expected:data.fingerprint};
        if(context&&Array.isArray(item.usedBy))setPreview({request,report:await context.api('run','edit',{workspace:context.workspace,request})});
        else{await saveFile(request);const result=await readFile(file,true);setData(result);setDocument(result.document||'');setEditing(false);}
      }
      catch(e){setError(e.message);} finally{setBusy(false);setSaving(false);}
    }}><Save size={15}/>校验并保存</button>}</div>
  </Dialog>;
}
