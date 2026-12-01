import {useEffect,useState} from 'react';
import {api} from '../api/client';
import {retryBusyRequest} from '../api/retryBusyRequest';

export function useApi<T>(path:string,init?:RequestInit,options?:{retryBusy?:boolean}){
  const [data,setData]=useState<T>();
  const [dataPath,setDataPath]=useState('');
  const [requestPath,setRequestPath]=useState(path);
  const [loading,setLoading]=useState(Boolean(path));
  const [error,setError]=useState('');
  const [attempt,setAttempt]=useState(0);
  const requestKey=JSON.stringify(init||{});
  const retryBusy=options?.retryBusy===true;
  useEffect(()=>{
    let active=true;
    const controller=new AbortController();
    setRequestPath(path);
    if(!path){setLoading(false);return()=>{active=false;controller.abort()}}
    setLoading(true);setError('');
    const request=()=>api<T>(path,{...init,signal:controller.signal});
    const result=retryBusy&&(!init?.method||init.method.toUpperCase()==='GET')
      ?retryBusyRequest(request,controller.signal):request();
    result.then(x=>{if(active){setData(x);setDataPath(path);setError('')}})
      .catch(e=>{if(active&&!(e instanceof DOMException&&e.name==='AbortError'))setError(e instanceof Error?e.message:'Не удалось загрузить данные')})
      .finally(()=>active&&setLoading(false));
    return()=>{active=false;controller.abort()}
  },[path,requestKey,retryBusy,attempt]);
  return {data,dataPath,loading:Boolean(path)&&(loading||requestPath!==path),error:requestPath===path?error:'',reload:()=>setAttempt(value=>value+1)}
}
