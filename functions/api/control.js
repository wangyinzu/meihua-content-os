import {authenticate,file,github,change,Fault,reply,failure} from '../../cloud_api/shared.js';
export async function onRequestPost({request,env}){try{
 if(request.headers.get('Origin')!==new URL(request.url).origin||!request.headers.get('Content-Type')?.startsWith('application/json'))throw new Fault('request_rejected',403);
 const actor=await authenticate(request,env);const raw=await request.text();if(raw.length>4096)throw new Fault('request_too_large',413);
 const body=JSON.parse(raw),current=await file(env,'control-plane.json');
 if(['manual_new_batch','recover_weekly','publish_receipt','metrics'].includes(body.action)){
  const runs=await github(env,'actions/runs?per_page=30');
  const active=runs.workflow_runs.some(r=>['queued','in_progress'].includes(r.status)&&['Weekly 14-candidate content cycle','Manual new 7-day content batch','Manual Weekly slot recovery','Manual owner publish and analytics receipt'].includes(r.name));
  if(active)throw new Fault('owner_operation_already_running',409);
 }
 const next=change(current.value,body,actor);
 if(next.reused)return reply({ok:true,reused:true});
 if(body.expected_version!==current.sha)throw new Fault('state_changed',409);
 const bytes=new TextEncoder().encode(JSON.stringify(next.value));let binary='';for(const b of bytes)binary+=String.fromCharCode(b);
 if(!next.reused)await github(env,'contents/control-plane.json',{method:'PUT',body:JSON.stringify({branch:'control-center-pages',sha:current.sha,message:`Control Center: ${body.action} (${body.request_id})`,content:btoa(binary)})});
 // Persist the auditable private request before dispatch. The runner reads this
 // record because repository-dispatch payloads are not reliable on every proxy.
 if(body.action==='import_url')await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_url_import'})});
 if(body.action==='swap_weekly')await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_weekly_swap'})});
 if(body.action==='manual_new_batch')await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_manual_new_batch',client_payload:{request_id:body.request_id}})});
 if(body.action==='recover_weekly')await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_manual_recovery',client_payload:{request_id:body.request_id}})});
 if(['publish_receipt','metrics'].includes(body.action))await github(env,'dispatches',{method:'POST',body:JSON.stringify({event_type:'content_os_manual_feedback',client_payload:{request_id:body.request_id}})});
 const messages={import_url:'项目链接已进入云端验证队列。',swap_weekly:'主稿与备选切换已进入云端队列，不会重新生成内容。',manual_new_batch:'独立手动批次已加入队列；不复用其他批次，不影响自动 Weekly。',recover_weekly:'已将指定 recoverable slots 加入 Recovery 队列，不会创建计划或 slots。',publish_receipt:'手动发布回执已进入持久化队列；该操作不会实际发布。',metrics:'表现数据已进入持久化队列；系统不会补造尚未到期的数据。',autonomous_on:'长期自动运营已开启；系统将在下一个既定窗口安全创建或恢复周任务。',autonomous_off:'长期自动运营已关闭；当前任务将在安全检查点暂停。'};
 return reply({ok:true,message:messages[body.action]||'云端闸门已保存；不会自动启动或重跑任务。'});
 }catch(e){return failure(e)}}
