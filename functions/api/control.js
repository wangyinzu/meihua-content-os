import {authenticate,file,github,change,Fault,reply,failure} from '../../cloud_api/shared.js';
export async function onRequestPost({request,env}){try{
 if(request.headers.get('Origin')!==new URL(request.url).origin||!request.headers.get('Content-Type')?.startsWith('application/json'))throw new Fault('request_rejected',403);
 const actor=await authenticate(request,env);const raw=await request.text();if(raw.length>4096)throw new Fault('request_too_large',413);
 const body=JSON.parse(raw),current=await file(env,'control-plane.json');
 const next=change(current.value,body,actor);
 if(next.reused)return reply({ok:true,reused:true});
 if(body.expected_version!==current.sha)throw new Fault('state_changed',409);
 // Repository dispatch only needs the token's existing Contents permission. The
 // workflow remains the sole runner and validates the same production gates.
 if(body.action==='import_url')await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_url_import',client_payload:{project_url:body.project_url,request_id:body.request_id}})});
 const bytes=new TextEncoder().encode(JSON.stringify(next.value));let binary='';for(const b of bytes)binary+=String.fromCharCode(b);
 await github(env,'contents/control-plane.json',{method:'PUT',body:JSON.stringify({branch:'control-center-pages',sha:current.sha,message:`Control Center: ${body.action} (${body.request_id})`,content:btoa(binary)})});
 return reply({ok:true,message:body.action==='import_url'?'项目链接已进入云端验证队列。':'云端闸门已保存；不会自动启动或重跑任务。'});
 }catch(e){return failure(e)}}
