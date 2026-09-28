const REPO='wangyinzu/meihua-content-os', BRANCH='control-center-pages';
export class Fault extends Error {constructor(code,status=503){super(code);this.status=status}}
const decode=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
export async function authenticate(request,env,fetcher=fetch){
 if(!env.CF_ACCESS_TEAM_DOMAIN||!env.CF_ACCESS_AUD||!env.GITHUB_CONTROL_TOKEN)throw new Fault('integration_required');
 const domain=env.CF_ACCESS_TEAM_DOMAIN;
 if(!/^[a-z0-9-]+\.cloudflareaccess\.com$/.test(domain))throw new Fault('invalid_auth_configuration');
 const jwt=request.headers.get('Cf-Access-Jwt-Assertion');if(!jwt)throw new Fault('login_required',401);
 try{
  const parts=jwt.split('.');if(parts.length!==3)throw Error();
  const header=JSON.parse(new TextDecoder().decode(decode(parts[0]))),p=JSON.parse(new TextDecoder().decode(decode(parts[1])));
  if(header.alg!=='RS256'||p.iss!=='https://'+domain||!p.sub||!p.email||!Number.isFinite(p.exp)||p.exp<=Date.now()/1000||(p.nbf&&p.nbf>Date.now()/1000)||!(Array.isArray(p.aud)?p.aud:[p.aud]).includes(env.CF_ACCESS_AUD))throw Error();
  const r=await fetcher('https://'+domain+'/cdn-cgi/access/certs',{signal:AbortSignal.timeout(8000)});if(!r.ok)throw Error();
  const keys=await r.json(),jwk=keys.keys?.find(k=>k.kid===header.kid);if(!jwk)throw Error();
  const key=await crypto.subtle.importKey('jwk',jwk,{name:'RSASSA-PKCS1-v1_5',hash:'SHA-256'},false,['verify']);
  if(!await crypto.subtle.verify('RSASSA-PKCS1-v1_5',key,decode(parts[2]),new TextEncoder().encode(parts[0]+'.'+parts[1])))throw Error();
  // Access policy restricts allowed identities; require explicit operator email too.
  if(!env.CONTROL_ALLOWED_EMAIL||p.email.toLowerCase()!==env.CONTROL_ALLOWED_EMAIL.toLowerCase())throw Error();
  return {sub:p.sub,email:p.email};
 }catch{throw new Fault('identity_rejected',403)}
}
export async function github(env,path,options={},fetcher=fetch){
 const r=await fetcher(`https://api.github.com/repos/${REPO}/${path}`,{...options,headers:{Authorization:`Bearer ${env.GITHUB_CONTROL_TOKEN}`,Accept:'application/vnd.github+json','Content-Type':'application/json','User-Agent':'meihua-control-center'},signal:AbortSignal.timeout(10000)});
 if(!r.ok)throw new Fault(r.status===409||r.status===422?'state_changed':'github_unavailable',r.status===409||r.status===422?409:503);
 return r.status===204?{}:r.json();
}
export async function file(env,name,fetcher=fetch){const r=await github(env,`contents/${name}?ref=${BRANCH}`,{},fetcher);return {sha:r.sha,value:JSON.parse(new TextDecoder().decode(decode(r.content.replace(/\s/g,''))))}}
export function validateControl(c){if(c.version!==1||['paused','ai_enabled','publishing_disabled','autonomous_operation'].some(k=>typeof c[k]!=='boolean')||c.publishing_disabled!==true)throw new Fault('control_invalid');return c}
export function change(c,body,actor,now=Date.now()){
 validateControl(c);
 const actions=['pause','resume','ai_off','ai_on','autonomous_on','autonomous_off','import_url','swap_weekly','manual_new_batch','recover_weekly','publish_receipt','metrics'];
 if(body.confirmed!==true||!actions.includes(body.action)||!/^[-a-zA-Z0-9]{16,80}$/.test(body.request_id||''))throw new Fault('invalid_control',400);
 let project;
 if(body.action==='import_url')try{project=new URL(body.project_url);if(project.protocol!=='https:'||project.username||project.password||project.port||body.project_url.length>2048)throw Error()}catch{throw new Fault('invalid_project_url',400)}
 if(body.action==='swap_weekly'&&(!/^week-\d{4}-\d{2}-\d{2}$/.test(body.plan_id||'')||!/^\d{4}-\d{2}-\d{2}$/.test(body.day||'')))throw new Fault('invalid_weekly_swap',400);
 let ownerPayload={};
 if(body.action==='manual_new_batch'){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(body.week_start||'')||new Date(body.week_start+'T00:00:00Z').getUTCDay()!==1)throw new Fault('invalid_manual_batch_week_start',400);
  if(body.allow_reuse!==undefined&&typeof body.allow_reuse!=='boolean')throw new Fault('invalid_reuse_choice',400);
  ownerPayload={week_start:body.week_start,allow_reuse:body.allow_reuse===true};
 }
 if(body.action==='recover_weekly'){
  const slots=body.slot_numbers;
  if(!/^week-\d{4}-\d{2}-\d{2}(?:-batch-[a-f0-9]{12})?$/.test(body.plan_id||'')||!Array.isArray(slots)||!slots.length||slots.some(n=>!Number.isInteger(n)||n<1||n>14)||new Set(slots).size!==slots.length)throw new Fault('invalid_recovery_request',400);
  ownerPayload={plan_id:body.plan_id,slot_numbers:[...slots].sort((a,b)=>a-b)};
 }
 if(body.action==='publish_receipt'){
  let u;try{u=new URL(body.url)}catch{throw new Fault('invalid_receipt_url',400)}
  const domains=body.platform==='douyin'?['douyin.com','iesdouyin.com']:body.platform==='xiaohongshu'?['xiaohongshu.com','xhslink.com']:[];
  const published=Date.parse(body.published_at);
  if(!/^[A-Za-z0-9_-]{1,100}$/.test(body.content_id||'')||!domains.some(d=>u.hostname===d||u.hostname.endsWith('.'+d))||u.protocol!=='https:'||u.username||u.password||!Number.isFinite(published)||published>now||body.external_id!=null&&(typeof body.external_id!=='string'||body.external_id.length>200))throw new Fault('invalid_receipt',400);
  ownerPayload={content_id:body.content_id,platform:body.platform,url:u.href,published_at:new Date(published).toISOString(),external_id:body.external_id||null};
 }
 if(body.action==='metrics'){
  const d=body.data||{};
  if(!Number.isInteger(body.job_id)||body.job_id<1||!['24h','72h','7d'].includes(body.window)||!['views','exposure'].includes(d.denominator)||!['organic','paid','unknown'].includes(d.traffic_type)||!d.definition||typeof d.definition!=='string'||d.definition.length>240||['exposure','views','likes','saves','comments','shares','follows'].some(k=>d[k]!=null&&(!Number.isSafeInteger(d[k])||d[k]<0)))throw new Fault('invalid_metrics',400);
  ownerPayload={job_id:body.job_id,window:body.window,data:Object.fromEntries(['denominator','traffic_type','definition','exposure','views','likes','saves','comments','shares','follows'].filter(k=>d[k]!==undefined).map(k=>[k,d[k]])),collected_at:new Date(now).toISOString()};
 }
 const old=c.receipts||[];const prev=old.find(r=>r.id===body.request_id);
 if(prev){if(prev.action!==body.action||prev.actor!==actor.sub)throw new Fault('request_conflict',409);return {value:c,reused:true}}
 if(c.changed_at&&now-Date.parse(c.changed_at)<5000)throw new Fault('control_rate_limited',429);
 const next={...c,changed_at:new Date(now).toISOString()};
 if(body.action==='pause'||body.action==='resume')next.paused=body.action==='pause';
 else if(body.action==='autonomous_on'){next.autonomous_operation=true;next.paused=false;next.ai_enabled=false}
 else if(body.action==='autonomous_off'){next.autonomous_operation=false;next.paused=true;next.ai_enabled=false;delete next.weekly_gate}
 else if(!['import_url','swap_weekly','manual_new_batch','manual_weekly','recover_weekly','publish_receipt','metrics'].includes(body.action))next.ai_enabled=body.action==='ai_on';
 if(body.action==='import_url')next.pending_import={request_id:body.request_id,project_url:project.href,requested_at:next.changed_at};
 if(body.action==='swap_weekly')next.pending_weekly_swap={request_id:body.request_id,plan_id:body.plan_id,day:body.day,requested_at:next.changed_at};
 if(['manual_new_batch','recover_weekly','publish_receipt','metrics'].includes(body.action))next.pending_owner_operation={...ownerPayload,payload:ownerPayload,request_id:body.request_id,kind:body.action,actor:actor.sub,requested_at:next.changed_at};
 next.receipts=[...old,{id:body.request_id,action:body.action,actor:actor.sub,at:next.changed_at,...(project?{source_host:project.hostname}:{}),before:{paused:c.paused,ai_enabled:c.ai_enabled,autonomous_operation:c.autonomous_operation},after:{paused:next.paused,ai_enabled:next.ai_enabled,autonomous_operation:next.autonomous_operation}}].slice(-100);
 return {value:next,reused:false};
}
export const reply=(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{'Content-Type':'application/json; charset=utf-8','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Vary':'Cookie, Cf-Access-Jwt-Assertion'}});
export const failure=e=>reply({error:e instanceof Fault?e.message:'service_unavailable'},e instanceof Fault?e.status:503);
