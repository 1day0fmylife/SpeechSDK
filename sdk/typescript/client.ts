export type Language = 'auto' | 'ru' | 'en' | 'kk';
export interface Session {session_id:string;next_seq:number;model:string;engine:string}
export interface Delta {seq:number;next_seq:number;raw_delta:string;text_delta:string;final:false}
export interface Result {raw:string;text:string;audio_ms:number;final:true}

/** Structured API error; code carries the server detail code (e.g. "capacity_exhausted"). */
export class SpeechError extends Error {
  constructor(
    readonly statusCode: number,
    readonly code: string,
    message: string,
    readonly retryAfterMs: number,
    readonly retryable: boolean,
  ) {
    super(message);
    this.name = 'SpeechError';
  }
}

/** Trusted server only: never expose the service token in a browser bundle.
 *  Requires Node.js >= 20.3 (AbortSignal.any) or an equivalent runtime. */
export class SpeechClient {
  constructor(
    private readonly base: string,
    private readonly token: string,
    /** Optional session owner (X-Client-Id); needed to retry finish() after a lost response. */
    private readonly clientId: string = '',
  ) {}

  private async call<T>(path:string,method:string,body?:BodyInit,type?:string,signal?:AbortSignal):Promise<T>{
    const headers:Record<string,string>={Authorization:`Bearer ${this.token}`};
    if(type)headers['Content-Type']=type;
    if(this.clientId)headers['X-Client-Id']=this.clientId;
    const timeout=AbortSignal.timeout(30000);
    const requestSignal=signal?AbortSignal.any([signal,timeout]):timeout;
    const res=await fetch(this.base.replace(/\/$/,'')+path,{method,headers,body,signal:requestSignal,redirect:'error'});
    if(!res.ok){
      let code='';
      let message=res.statusText||`HTTP ${res.status}`;
      try{
        const payload=await res.json() as {detail?:unknown};
        if(typeof payload.detail==='string'&&payload.detail){code=payload.detail;message=payload.detail}
      }catch{/* non-JSON error body */}
      const retryAfter=Number(res.headers.get('Retry-After'));
      const retryAfterMs=Number.isFinite(retryAfter)&&retryAfter>=0?retryAfter*1000:0;
      const retryable=res.status===408||res.status===429||res.status===503;
      throw new SpeechError(res.status,code,message,retryAfterMs,retryable);
    }
    if(res.status===204)return undefined as T;
    return await res.json() as T;
  }

  start(language:Language='auto',signal?:AbortSignal){return this.call<Session>('/v1/sessions','POST',JSON.stringify({language}),'application/json',signal)}
  async send(s:Session,pcm:ArrayBuffer,signal?:AbortSignal){const d=await this.call<Delta>(`/v1/sessions/${s.session_id}/chunks/${s.next_seq}`,'PUT',pcm,'application/octet-stream',signal);s.next_seq=d.next_seq;return d}
  finish(s:Session,signal?:AbortSignal){return this.call<Result>(`/v1/sessions/${s.session_id}/finish`,'POST',undefined,undefined,signal)}
  abort(s:Session,signal?:AbortSignal){return this.call<void>(`/v1/sessions/${s.session_id}`,'DELETE',undefined,undefined,signal)}
}