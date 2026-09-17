import {authenticate,file,Fault,failure} from '../../cloud_api/shared.js';

export function imageType(bytes){
 if(bytes[0]===0xff&&bytes[1]===0xd8&&bytes[2]===0xff)return'image/jpeg';
 if(bytes[0]===0x89&&bytes[1]===0x50&&bytes[2]===0x4e&&bytes[3]===0x47)return'image/png';
 if(bytes[0]===0x47&&bytes[1]===0x49&&bytes[2]===0x46&&bytes[3]===0x38)return'image/gif';
 if(bytes[0]===0x52&&bytes[1]===0x49&&bytes[2]===0x46&&bytes[3]===0x46&&bytes[8]===0x57&&bytes[9]===0x45&&bytes[10]===0x42&&bytes[11]===0x50)return'image/webp';
 if(bytes[4]===0x66&&bytes[5]===0x74&&bytes[6]===0x79&&bytes[7]===0x70&&bytes[8]===0x61&&bytes[9]===0x76&&bytes[10]===0x69&&bytes[11]===0x66)return'image/avif';
 return null;
}

export async function onRequestGet({request,env}){try{
 await authenticate(request,env);
 const id=new URL(request.url).searchParams.get('id')||'';
 if(!/^[-a-zA-Z0-9]{8,100}$/.test(id))throw new Fault('invalid_asset',400);
 const view=(await file(env,'cockpit-view.json')).value;
 const asset=(view.projects||[]).flatMap(p=>p.assets||[]).find(a=>a.id===id);
 if(!asset?.durable_asset_id)throw new Fault('asset_unavailable',404);
 const etag=`"asset-${asset.durable_asset_id}"`;
 if(request.headers.get('If-None-Match')===etag)return new Response(null,{status:304,headers:{'Cache-Control':'private, max-age=86400','ETag':etag,'Vary':'Cookie, Cf-Access-Jwt-Assertion'}});
 const response=await fetch(`https://api.github.com/repos/wangyinzu/meihua-content-os/releases/assets/${asset.durable_asset_id}`,{headers:{Authorization:`Bearer ${env.GITHUB_CONTROL_TOKEN}`,Accept:'application/octet-stream','User-Agent':'meihua-control-center'},redirect:'follow',signal:AbortSignal.timeout(15000)});
 if(!response.ok)throw new Fault('asset_unavailable',503);
 const size=Number(response.headers.get('Content-Length')||0);if(size>25*1024*1024)throw new Fault('asset_unavailable',503);
 const body=await response.arrayBuffer();if(body.byteLength>25*1024*1024)throw new Fault('asset_unavailable',503);
 const type=imageType(new Uint8Array(body,0,Math.min(body.byteLength,12)));if(!type)throw new Fault('asset_unavailable',503);
 return new Response(body,{status:200,headers:{'Content-Type':type,'Content-Length':String(body.byteLength),'Cache-Control':'private, max-age=86400','ETag':etag,'X-Content-Type-Options':'nosniff','Content-Security-Policy':"default-src 'none'",'Vary':'Cookie, Cf-Access-Jwt-Assertion'}});
 }catch(e){return failure(e)}}
