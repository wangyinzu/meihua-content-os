/* Private cloud transport over the existing presentation layer. No AI requests. */
const snapshotLoad=load,snapshotSystem=system;
let publicAssets=new Map(),cloudActive=false;
async function loadCloud(){
 try{
  const r=await fetch('/api/live',{credentials:'same-origin',redirect:'error',cache:'no-store'});
  if(!r.ok){cloudActive=false;document.body.dataset.cloudState='degraded';return false}
  const state=await r.json();
  if(!state.integration_ready||!state.origin)throw Error();
  if(!publicAssets.size)for(const p of data?.projects||[])for(const a of p.assets)publicAssets.set(a.id,a);
  for(const p of state.projects)for(const a of p.assets){const old=publicAssets.get(a.id);if(old?.public_image){a.public_image=old.public_image;a.original_image=old.original_image;a.available=true}}
  data=state;source='cloud';cloudActive=true;render();return true;
 }catch{cloudActive=false;document.body.dataset.cloudState='degraded';return false}
}
load=async()=>{if(!await loadCloud()){await snapshotLoad();toast('当前显示公开快照；云端连接尚未授权或暂不可用。')}};
system=()=>snapshotSystem()+`<section class="section"><div class="eyebrow">CLOUD CONTROL</div><h2>云端控制</h2>${cloudActive?`<p>最近核验：${esc(time(data.origin.checked_at))}。闸门在任务入口和下一次模型请求前检查；已发送的请求不能撤回。恢复不会启动任务。</p><button class="pill-button" data-cloud-action="${data.paused?'resume':'pause'}">${data.paused?'恢复云端运行许可':'暂停云端任务'}</button> <button class="pill-button" data-cloud-action="${data.controls.ai_enabled?'ai_off':'ai_on'}">${data.controls.ai_enabled?'关闭 AI 许可':'开启 AI 许可'}</button><div class="detail-list">${(data.active_steps||[]).map(s=>`<div><dt>${esc(readable(s.status))}</dt><dd>${esc(s.name)}</dd></div>`).join('')||'<p>当前没有执行中的云端作业。等待下次已配置任务。</p>'}</div><div class="detail-list"><div><dt>待审核</dt><dd>${esc(String((data.review_records||[]).length))} 条</dd></div><div><dt>发布状态</dt><dd>${data.controls.publishing_disabled?'已关闭':'受控'}</dd></div><div><dt>最近作业</dt><dd>${esc(String((data.publish_jobs||[]).length))} 条记录</dd></div></div>`:'<p>云端登录与服务端凭据尚未完成配置，或连接暂不可用。当前展示快照；所有云端写操作关闭。</p><a class="text-link" href="/api/login">登录云端控制 ↗</a>'}</section>`;
const originalBind=bind;
bind=()=>{originalBind();document.querySelectorAll('[data-control]').forEach(b=>{b.disabled=true;b.textContent='使用下方云端控制'});document.querySelectorAll('[data-cloud-action]').forEach(b=>b.onclick=()=>cloudConfirm(b.dataset.cloudAction))};
function cloudConfirm(action){const name={pause:'暂停云端任务',resume:'恢复运行许可',ai_off:'关闭 AI 许可',ai_on:'开启 AI 许可'}[action];const version=data.control_version,id=crypto.randomUUID();openDetail(name+'？','<p>仅修改云端闸门，并保留操作记录。不会启动任务、重置成功结果、扩大预算或开启真实发布。已发出的请求可能仍在完成。</p><div class="modal-actions"><button class="pill-button" id="cancelCloud">取消</button><button class="pill-button primary" id="confirmCloud">确认</button></div>');$('#cancelCloud').onclick=()=>$('#detail').close();$('#confirmCloud').onclick=async()=>{const button=$('#confirmCloud');button.disabled=true;try{const r=await fetch('/api/control',{method:'POST',credentials:'same-origin',redirect:'error',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,confirmed:true,expected_version:version,request_id:id})});if(!r.ok)throw Error();$('#detail').close();await loadCloud();toast('闸门已保存；未启动任务。')}catch{toast('操作未确认。请刷新状态核对；不会自动重试。');button.disabled=false}}}
// Only visible, authenticated pages poll; 90 seconds, no background AI or task dispatch.
setInterval(()=>{if(cloudActive&&!document.hidden&&!$('#detail').open)loadCloud()},90000);
setTimeout(()=>loadCloud(),1200);
const baseRender=render;
render=()=>{baseRender();if(cloudActive){const n=document.querySelector('.source-note');if(n)n.textContent=`云端记录截至 ${time(data.origin.as_of)} · 最近连接 ${time(data.origin.checked_at)} · 可见页面每 90 秒检查；业务数据在任务持久化后更新。`;}};
