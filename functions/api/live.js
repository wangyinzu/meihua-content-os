import {authenticate,file,github,validateControl,reply,failure} from '../../cloud_api/shared.js';
export function attachAssetRoutes(state,fallback={}){
 const cached=new Map((fallback.projects||[]).flatMap(project=>(project.assets||[]).map(asset=>[asset.id,asset])));
 for(const project of state.projects||[])for(const asset of project.assets||[]){
  const previous=cached.get(asset.id);
  if(asset.durable_asset_id){asset.public_image=`/api/asset?id=${encodeURIComponent(asset.id)}`;asset.available=true;}
  else{
   const image=previous?.public_image||asset.public_image;
   if(typeof image==='string'&&/^\/?images\/[A-Za-z0-9._-]+$/.test(image)){
    asset.public_image='/'+image.replace(/^\//,'');
    const original=previous?.original_image||asset.original_image;
    if(typeof original==='string'&&/^\/?images\/[A-Za-z0-9._-]+$/.test(original))asset.original_image='/'+original.replace(/^\//,'');
    asset.available=true;
   }
  }
  delete asset.durable_asset_id;
 }
 return state;
}
export function liveStatus({paused,running,error,providerStatus}){
 return paused?'Paused':running?'Working':providerStatus==='Degraded'?'Recorded calls include failures':providerStatus==='Healthy'?'Recorded calls include success':'Provider health unverified';
}
export function ownerOperationForView(control){
 const op=control.pending_owner_operation;
 if(!op||!['manual_new_batch','recover_weekly'].includes(op.kind))return null;
 const payload=op.payload||op;
 return {kind:op.kind,requested_at:op.requested_at||null,week_start:payload.week_start||null,plan_id:payload.plan_id||null,slot_numbers:Array.isArray(payload.slot_numbers)?payload.slot_numbers:[]};
}
export async function onRequestGet({request,env}){try{
 await authenticate(request,env);
 const [view,control,runs,fallback]=await Promise.all([file(env,'cockpit-view.json'),file(env,'control-plane.json'),github(env,'actions/runs?per_page=30'),file(env,'control-center/state.json')]);
 const c=validateControl(control.value),state=attachAssetRoutes(view.value,fallback.value);
 state.origin={...state.origin,writable:true,kind:'cloud_live',label:'云端最新持久化记录',checked_at:new Date().toISOString()};
 state.paused=c.paused;state.controls={...state.controls,ai_enabled:c.ai_enabled,autonomous_operation:c.autonomous_operation,publishing_disabled:true};
 state.owner_operation=ownerOperationForView(c);
 state.autonomous_operation={enabled:c.autonomous_operation,changed_at:c.changed_at||null,next_schedule:'每周四 09:00（Asia/Shanghai）补库；周五至周日 09:00 续跑生产'};
 state.control_version=control.sha;state.integration_ready=true;
 state.cloud_runs=runs.workflow_runs.filter(r=>r.name!=='Control Center read projection').map(r=>({id:r.id,name:r.name,event:r.event,status:r.status,conclusion:r.conclusion,created_at:r.created_at,started_at:r.run_started_at,updated_at:r.updated_at,url:r.html_url}));
 const running=state.cloud_runs.find(r=>r.status==='in_progress');
 state.active_steps=[];
 if(running){const jobs=await github(env,`actions/runs/${running.id}/jobs?per_page=10`);state.active_steps=jobs.jobs.flatMap(j=>(j.steps||[]).map(s=>({name:s.name,status:s.status,conclusion:s.conclusion,started_at:s.started_at,completed_at:s.completed_at})));}
 state.status=liveStatus({paused:c.paused,running:Boolean(running),error:state.error,providerStatus:state.provider_status});
 state.runner={online_verified:Boolean(running),mode:'ephemeral_actions',last_runs:state.cloud_runs};
 return reply(state);
 }catch(e){return failure(e)}}
