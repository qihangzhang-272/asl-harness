import React,{useEffect,useState} from 'react';
import {FileText} from 'lucide-react';

export default function RunResults({api,sessionId,onArtifact,onChat}){
  const [activity,setActivity]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    let stopped=false,timer;
    const poll=async()=>{
      try{const value=await api('activity',{sessionId});if(!stopped){setActivity(value);setError('');}}
      catch(e){if(!stopped)setError(e.message);}
      finally{if(!stopped)timer=setTimeout(poll,1500);}
    };
    if(sessionId)poll();
    return ()=>{stopped=true;clearTimeout(timer);};
  },[sessionId,api]);
  const status=activity?.status;
  const notice=error?'产物读取失败':status==='failed'?'执行出错':status==='waiting'?'等待确认':status==='running'?(activity.activeSkill?.title||'DeepSeek 正在工作'):'';
  return <div className="asl-run-results" aria-label="执行状态与产物">
    {notice&&<button className="asl-btn" onClick={onChat} title={error||notice}>{notice}</button>}
    {activity?.artifacts.map(item=><button key={item.path} className="asl-btn" title={item.path} onClick={()=>onArtifact(item.path)}><FileText size={14}/>{item.title}</button>)}
  </div>;
}
