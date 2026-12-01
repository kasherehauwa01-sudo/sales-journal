import {ApiError} from './client';

function wait(ms:number,signal:AbortSignal){
  return new Promise<void>((resolve,reject)=>{
    signal.throwIfAborted();
    const abort=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'))};
    const timer=setTimeout(()=>{signal.removeEventListener('abort',abort);resolve()},ms);
    signal.addEventListener('abort',abort,{once:true});
  });
}

// Only opt-in read requests use retries. Keep both attempts and waiting bounded.
export async function retryBusyRequest<T>(request:()=>Promise<T>,signal:AbortSignal):Promise<T>{
  for(let attempt=0;;attempt++){
    signal.throwIfAborted();
    try{return await request()}
    catch(error){
      if(!(error instanceof ApiError)||error.status!==503||attempt>=3)throw error;
      const header=error.retryAfter?.trim();
      const seconds=header&&/^\d+$/.test(header)?Number(header):NaN;
      const delay=Number.isFinite(seconds)?seconds*1000:header?Date.parse(header)-Date.now():NaN;
      // Do not retry sooner than the server asks; very long delays stay manual.
      if(Number.isFinite(delay)&&delay>60000)throw error;
      await wait(Number.isFinite(delay)?Math.max(1000,delay):10000,signal);
    }
  }
}
