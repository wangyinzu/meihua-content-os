import assert from 'node:assert/strict';
import {authenticate,change,validateControl} from './cloud_api/shared.js';
const env={CF_ACCESS_TEAM_DOMAIN:'unit.cloudflareaccess.com',CF_ACCESS_AUD:'test-aud',GITHUB_CONTROL_TOKEN:'test-only',CONTROL_ALLOWED_EMAIL:'owner@example.test'};
const key=await crypto.subtle.generateKey({name:'RSASSA-PKCS1-v1_5',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['sign','verify']);
const jwk=await crypto.subtle.exportKey('jwk',key.publicKey);jwk.kid='unit';
const enc=x=>Buffer.from(JSON.stringify(x)).toString('base64url');
async function request(changes={}){const h=enc({alg:'RS256',kid:'unit'}),p=enc({iss:'https://unit.cloudflareaccess.com',aud:['test-aud'],sub:'user-1',email:'owner@example.test',exp:Date.now()/1000+300,...changes}),sig=await crypto.subtle.sign('RSASSA-PKCS1-v1_5',key.privateKey,new TextEncoder().encode(h+'.'+p));return new Request('https://site.pages.dev/api/live',{headers:{'Cf-Access-Jwt-Assertion':h+'.'+p+'.'+Buffer.from(sig).toString('base64url')}})}
const certs=async()=>Response.json({keys:[jwk]});let count=0;
await assert.rejects(authenticate(new Request('https://test/'),{}),/integration_required/);count++;
await assert.rejects(authenticate(new Request('https://test/'),env),/login_required/);count++;
assert.equal((await authenticate(await request(),env,certs)).sub,'user-1');count++;
for(const x of [{aud:['wrong']},{exp:0},{iss:'https://evil.test'},{email:'attacker@example.test'}]){await assert.rejects(authenticate(await request(x),env,certs),/identity_rejected/);count++}
const c={version:1,paused:true,ai_enabled:false,publishing_disabled:true,receipts:[]},body={action:'resume',confirmed:true,request_id:'unit-request-0000001'},actor={sub:'user-1'};
const n=change(c,body,actor);assert.equal(n.value.paused,false);assert.equal(n.value.publishing_disabled,true);assert.equal(n.value.receipts.length,1);count++;
assert.equal(change(n.value,body,actor).reused,true);count++;
assert.throws(()=>change(c,{...body,action:'publish'},actor),/invalid_control/);count++;
assert.throws(()=>change(c,{...body,confirmed:false},actor),/invalid_control/);count++;
assert.throws(()=>validateControl({...c,publishing_disabled:false}),/control_invalid/);count++;
assert.throws(()=>change(n.value,{...body,request_id:'unit-request-0000002'},actor),/rate_limited/);count++;
const imported=change({...c,changed_at:null},{action:'import_url',confirmed:true,request_id:'unit-import-00000001',project_url:'https://studio.example/projects/one'},actor);
assert.equal(imported.value.receipts[0].source_host,'studio.example');
assert.equal('project_url' in imported.value.receipts[0],false);count++;
assert.equal(imported.value.pending_import.project_url,'https://studio.example/projects/one');count++;
assert.throws(()=>change(c,{action:'import_url',confirmed:true,request_id:'unit-import-00000002',project_url:'http://studio.example/project'},actor),/invalid_project_url/);count++;
console.log(count+' cloud API security assertions passed');
