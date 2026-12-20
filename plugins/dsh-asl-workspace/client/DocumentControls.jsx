import React,{useRef,useState,useEffect} from 'react';
import {Minus,Plus} from 'lucide-react';

export function ResizeHandle({label,value,onChange,min,max,reverse=false}){
  const drag=useRef(null);
  return <div className={'asl-resize'+(reverse?' left':'')} role="separator" tabIndex={0} aria-label={label} aria-orientation="vertical" aria-valuenow={value} aria-valuemin={min} aria-valuemax={max} onKeyDown={e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();onChange(Math.max(min,Math.min(max,value+(e.key==='ArrowRight'?20:-20)*(reverse?-1:1))));}}} onPointerDown={e=>{e.currentTarget.setPointerCapture(e.pointerId);drag.current={x:e.clientX,width:e.currentTarget.parentElement.getBoundingClientRect().width};}} onPointerMove={e=>{if(drag.current)onChange(Math.max(min,Math.min(max,drag.current.width+(e.clientX-drag.current.x)*(reverse?-1:1))));}} onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}}/>;
}
export function useSavedSize(key, initial, min, max){
  const [value,setValue]=useState(()=>{const saved=Number(localStorage.getItem(key));return saved>=min&&saved<=max?saved:initial;});
  useEffect(()=>{localStorage.setItem(key,String(value));},[key,value]);
  return [value,setValue];
}

export function ZoomControl({value,onChange}){
  return <div className="asl-reading-zoom" role="group" aria-label="正文字号"><button className="asl-btn" aria-label="缩小正文" disabled={value<=75} onClick={()=>onChange(value-25)}><Minus size={14}/></button><button className="asl-btn" aria-label="恢复正文到 100%" title="恢复到 100%" onClick={()=>onChange(100)}>{value}%</button><button className="asl-btn" aria-label="放大正文" disabled={value>=200} onClick={()=>onChange(value+25)}><Plus size={14}/></button></div>;
}

export function withFileNewlines(text,original=''){
  if(!original?.includes('\r\n'))return text;
  const normalized=original.replaceAll('\r\n','\n');
  if(text===normalized)return original;
  return original.replaceAll('\r\n','').includes('\n')?text:text.replaceAll('\n','\r\n');
}

export function scrollPosition(el){return el?el.scrollTop/Math.max(1,el.scrollHeight-el.clientHeight):0;}
export function restorePosition(el,position){if(el)el.scrollTop=position*Math.max(0,el.scrollHeight-el.clientHeight);}
