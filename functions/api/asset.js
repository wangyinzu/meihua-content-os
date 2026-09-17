import {authenticate,file,Fault,failure} from '../../cloud_api/shared.js';

export async function onRequestGet({request,env}){try{
 await authenticate(request,env);
 const id=new URL(request.url).searchParams.get('id')||'';
 if(!/^[-a-zA-Z0-9]{8,100}$/.test(id))throw new Fault('invalid_asset',400);
 const view=(await file(env,'cockpit-view.json')).value;
 const asset=(view.projects||[]).flatMap(p=>p.assets||[]).find(a=>a.id===id);
 if(!asset?.durable_asset_id)throw new Fault('asset_unavailable',404);
 const response=await fetch(`https://api.github.com/repos/wangyinzu/meihua-content-os/releases/assets/${asset.durable_asset_id}`,{headers:{Authorization:`Bearer ${env.GITHUB_CONTROL_TOKEN}`,Accept:'application/octet-stream','User-Agent':'meihua-control-center'},redirect:'follow',signal:AbortSignal.timeout(15000)});
 if(!response.ok)throw new Fault('asset_unavailable',503);
 return new Response(response.body,{status:200,headers:{'Content-Type':response.headers.get('Content-Type')||'image/jpeg','Cache-Control':'private, max-age=3600','X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'",'Vary':'Cookie, Cf-Access-Jwt-Assertion'}});
 }catch(e){return failure(e)}}
