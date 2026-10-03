import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const nodes=new Map(),intervals=[];
const element=selector=>{if(!nodes.has(selector))nodes.set(selector,{open:false,addEventListener(){},classList:{add(){},remove(){}}});return nodes.get(selector)};
let requests=0;
const context=vm.createContext({window:{addEventListener(){}},document:{hidden:false,querySelector:element,querySelectorAll:()=>[],addEventListener(){}},location:{hash:'#today'},localStorage:{setItem(){}},setInterval:(fn,ms)=>intervals.push({fn,ms}),setTimeout(){},fetch(){requests++;throw Error('Tests must not access a backend')}});
const ui=readFileSync(new URL('./control-center/app.js',import.meta.url),'utf8');
vm.runInContext(ui.replace(/;load\(\);(?=\r?\n)/,';'),context);
const project=(id,name)=>({id,name,assets:[{id:id+'-cover',available:true,public_image:'/api/asset?id='+id+'-cover'}],facts:[]});
const output=(id,plan,name,updated)=>({content_id:id,plan_id:plan,project_id:id,project_name:name,day:'2026-10-11',role:'primary',status:'production_complete',batch_label:plan==='auto-old'?'Auto Weekly':'Manual',batch_start:'2026-10-05',batch_end:'2026-10-11',updated_at:updated,visual_package:{asset_ids:[id+'-cover'],image_order:[id+'-cover'],cover_asset:id+'-cover'},drafts:{douyin:{title:'最终标题',body:'最终文稿'},xiaohongshu:{title:'最终标题',body:'最终文稿'}},reviews:{douyin:{status:'passed'},xiaohongshu:{status:'passed'}}});
const makeState=()=>({origin:{kind:'cloud_live',writable:true,as_of:'2026-10-03T04:19:34Z'},selected_project:'research-old',error:'TimeoutError',stages:[{name:'OLD_COMPOSE_BLOCKED',state:'blocked'}],journal:[{summary:{error:'TimeoutError'}}],projects:[project('research-old','Villa DR'),project('old-work','旧批次成品'),project('new-work','刚完成的新项目')],memory:{content_memory:[]},content_library:[output('old-work','auto-old','旧批次成品','2026-10-01T01:00:00Z'),output('new-work','manual-new','刚完成的新项目','2026-10-03T04:19:00Z')],weekly_plan:{plan:{id:'auto-old',state:'recoverable'},slots:[{status:'recoverable',project_name:'旧项目',day:'2026-09-29'}]},today_summary:{batch:{id:'manual-new',label:'Manual',start:'2026-10-05',end:'2026-10-11',state:'completed',updated_at:'2026-10-03T04:19:00Z',total:14,completed:14,recoverable:0,pending:0,running:0},latest_completed_content_ids:['new-work']},cloud_runs:[{id:3,name:'Run-owned AI gate cleanup',status:'completed',conclusion:'success',created_at:'2026-10-03T04:20:00Z',url:'https://github.com/test/cleanup'},{id:1,name:'Weekly 14-candidate content cycle',status:'completed',conclusion:'failure',created_at:'2026-10-01T01:00:00Z',url:'https://github.com/test/old'},{id:2,name:'Manual Weekly slot recovery',event:'workflow_dispatch',status:'completed',conclusion:'success',created_at:'2026-10-03T04:00:00Z',updated_at:'2026-10-03T04:19:00Z',url:'https://github.com/test/latest'}]});
const render=state=>{context.fixture=state;return vm.runInContext('data=fixture;today()',context)};
let checks=0;

let state=makeState(),html=render(state);
assert.match(html,/14\/14 完成/);assert.match(html,/Manual · 2026-10-05 — 2026-10-11/);assert.match(html,/0 个待 Recovery/);assert.match(html,/批次已完成/);
assert.doesNotMatch(html,/Villa DR|OLD_COMPOSE_BLOCKED|TimeoutError|旧批次成品|2026-09-29/);checks++;
assert.match(html,/刚完成的新项目/);assert.match(html,/data-final-slot="new-work"/);assert.match(html,/src="\/api\/asset\?id=new-work-cover"/);assert.doesNotMatch(html,/data-project=/);checks++;
assert.match(html,/手动 Recovery/);assert.match(html,/查看任务/);assert.match(html,/https:\/\/github.com\/test\/latest/);assert.doesNotMatch(html,/https:\/\/github.com\/test\/(old|cleanup)/);checks++;
assert.match(html,/href="#content">内容生产与恢复/);assert.doesNotMatch(html,/data-owner-run=/);checks++;

state=makeState();state.today_summary.batch={...state.today_summary.batch,state:'producing',completed:10,recoverable:3,pending:0,running:1};state.cloud_runs[2].status='in_progress';state.cloud_runs[2].conclusion=null;html=render(state);
assert.match(html,/10\/14 完成 · 3 个待 Recovery · 批次执行中 · 0 个待处理/);assert.match(html,/正在运行/);checks++;
state.cloud_runs[2].status='waiting';html=render(state);assert.match(html,/已排队/);assert.doesNotMatch(html,/>失败</);checks++;

state=makeState();state.origin={...state.origin,kind:'public_snapshot',writable:false};state.cloud_runs=[];html=render(state);
assert.match(html,/公开投影快照，非实时运行状态/);assert.match(html,/当前数据源未提供最近生产任务状态/);assert.doesNotMatch(html,/云端只读投影；批次进度|正在运行|TimeoutError/);checks++;
state.cloud_runs=makeState().cloud_runs;html=render(state);assert.match(html,/快照记录/);assert.match(html,/不代表当前实时任务状态/);checks++;

state=makeState();delete state.today_summary;state.weekly_plan={plan:{id:'current'},slots:[{day:'2026-10-05',status:'production_complete',updated_at:'2026-10-03T04:19:00Z',batch_label:'Auto Weekly'},{day:'2026-10-11',status:'recoverable'}]};html=render(state);
assert.match(html,/1\/2 完成/);assert.match(html,/Auto Weekly · 2026-10-05 — 2026-10-11/);assert.doesNotMatch(html,/Villa DR/);checks++;
state.weekly_plan=null;state.content_library=[];html=render(state);assert.match(html,/尚无生产批次/);assert.match(html,/暂无完成的内容/);checks++;

const poll=intervals.find(x=>x.ms===90000);assert.ok(poll);
state=makeState();state.origin={...state.origin,kind:'public_snapshot',writable:false};render(state);context.window.nextState=makeState();context.window.nextState.origin=state.origin;context.window.nextState.content_library[1].project_name='轮询后完成的项目';
vm.runInContext('load=async()=>{window.loads=(window.loads||0)+1;data=window.nextState}',context);poll.fn();
assert.equal(context.window.loads,1);assert.match(vm.runInContext('today()',context),/轮询后完成的项目/);checks++;
context.document.hidden=true;poll.fn();assert.equal(context.window.loads,1);context.document.hidden=false;element('#detail').open=true;poll.fn();assert.equal(context.window.loads,1);element('#detail').open=false;context.window.nextState.origin={kind:'cloud_live',writable:true};poll.fn();assert.equal(context.window.loads,1);checks++;
assert.equal(requests,0);assert.match(readFileSync(new URL('./control-center/index.html',import.meta.url),'utf8'),/app\.js\?v=today-batch-20261003-v2/);checks++;
console.log(`Today isolated UI: ${checks} checks passed; no backend or Provider requests`);
