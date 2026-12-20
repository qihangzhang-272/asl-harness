import { useEffect, useRef, useState } from 'react';
import { LoaderCircle, X } from 'lucide-react';
import {coreError} from '../../packages/asl-canvas/src/presentation.mjs';

const cancellable = new Set(['run', 'readSkill', 'githubSkills', 'repositoryOverview', 'localSkills', 'localModes', 'native', 'mcp', 'discover', 'repositoryUpdates']);

export function useReadTasks(onError) {
  const pending = useRef(new Map());
  const [items, setItems] = useState([]);
  function cancel(key) {
    const request = pending.current.get(key);
    if (!request) return;
    pending.current.delete(key);
    window.asl.cancelRead(request.id).catch(() => {});
    request.onCancel?.();
    setItems([...pending.current.values()]);
  }
  async function read(key, label, work, onCancel) {
    cancel(key);
    const request = { id: crypto.randomUUID(), key, label, onCancel };
    pending.current.set(key, request);
    setItems([...pending.current.values()]);
    const current = () => pending.current.get(key) === request;
    const call = async (method, ...args) => {
      if (!current()) throw new Error('读取已取消');
      const reply = cancellable.has(method)
        ? await window.asl.read(request.id, method, args)
        : await window.asl[method](...args);
      if (!current()) throw new Error('读取已取消');
      if (!reply.ok) throw coreError(reply);
      return reply.value;
    };
    try { const result = await work(call); return current() ? result : undefined; }
    catch (error) { if (current()) onError(error); }
    finally {
      if (current()) { pending.current.delete(key); setItems([...pending.current.values()]); }
    }
  }
  useEffect(() => () => {
    for (const request of pending.current.values()) window.asl.cancelRead(request.id).catch(() => {});
    pending.current.clear();
  }, []);
  return { read, cancel, items };
}

export function ReadStatus({ tasks }) {
  return tasks.items.length > 0 && <div className="read-status" aria-live="polite">
    {tasks.items.map(item => <div key={item.key}><LoaderCircle size={16} className="spin"/>
      <span>{item.label}</span><button className="text-button" aria-label={`取消${item.label}`} onClick={() => tasks.cancel(item.key)}><X size={14}/>取消</button>
    </div>)}
  </div>;
}
