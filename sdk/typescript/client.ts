export type Language = 'auto' | 'ru' | 'en' | 'kk';
export interface Session {session_id:string;next_seq:number;model:string;engine:string}
export interface Delta {seq:number;next_seq:number;raw_delta:string;text_delta:string;final:false}
export interface Result {raw:string;text:string;audio_ms:number;final:true}
/** Trusted server only: never expose the service token in a browser bundle. */
export class SpeechClient {
  constructor(private readonly base: string, private readonly token: string) {}
  private async call<T>(path:string,method:string,body?:BodyInit,type?:string,signal?:AbortSignal):Promise<T>{
    const headers:Record<string,string>={Authorization:`Bearer ${this.token}`};
    if(type)headers['Content-Type']=type;
    const res=await fetch(this.base.replace(/\/$/,'')+path,{method,headers,body,signal:signal??AbortSignal.timeout(30000),redirect:'error'});
    if(!res.ok)throw new Error(`speechkit HTTP ${res.status}`);
    if(res.status===204)return undefined as T;
    return await res.json() as T;
  }
  start(language:Language='auto',signal?:AbortSignal){return this.call<Session>('/v1/sessions','POST',JSON.stringify({language}),'application/json',signal)}
  async send(s:Session,pcm:ArrayBuffer,signal?:AbortSignal){const d=await this.call<Delta>(`/v1/sessions/${s.session_id}/chunks/${s.next_seq}`,'PUT',pcm,'application/octet-stream',signal);s.next_seq=d.next_seq;return d}
  finish(s:Session,signal?:AbortSignal){return this.call<Result>(`/v1/sessions/${s.session_id}/finish`,'POST',undefined,undefined,signal)}
  abort(s:Session,signal?:AbortSignal){return this.call<void>(`/v1/sessions/${s.session_id}`,'DELETE',undefined,undefined,signal)}
}
