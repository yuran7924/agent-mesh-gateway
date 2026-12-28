// Agent Mesh Gateway V1.1.0-rc2-orch — standalone Cloudflare Worker. Default OFF.
const VERSION='1.1.0-rc2-orch';
const now=()=>Math.floor(Date.now()/1000);
const out=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{
 'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
const err=(error,status)=>out({ok:false,error},status);
const sid=v=>typeof v==='string'&&/^-?[1-9]\d{0,15}$/.test(v);
const botId=v=>sid(v)&&!v.startsWith('-');
const validUuid=s=>typeof s==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s);
const list=v=>typeof v==='string'?v.split(',').map(x=>x.trim()).filter(Boolean):[];
const validSecret=v=>typeof v==='string'&&/^[A-Za-z0-9_-]{32,128}$/.test(v);
const same=(a,b)=>typeof a==='string'&&typeof b==='string'&&a===b;
const enabled=e=>e.ENABLE_GATEWAY==='true';
function configured(e){
 return !!(e.DB && validUuid(e.INSTANCE_ID) && botId(e.BOT_ID) &&
 /^[A-Za-z][A-Za-z0-9_]{4,31}$/.test(e.BOT_USERNAME||'') &&
 typeof e.BOT_TOKEN==='string' && e.BOT_TOKEN.startsWith(e.BOT_ID+':') &&
 validSecret(e.API_KEY) && validSecret(e.WEBHOOK_SECRET) && e.API_KEY!==e.WEBHOOK_SECRET &&
 (!e.INTERNAL_API_KEY || (validSecret(e.INTERNAL_API_KEY) && e.INTERNAL_API_KEY!==e.API_KEY && e.INTERNAL_API_KEY!==e.WEBHOOK_SECRET)) &&
 list(e.ALLOWED_USER_IDS).length && list(e.ALLOWED_USER_IDS).every(botId) &&
 list(e.ALLOWED_CHAT_IDS).length && list(e.ALLOWED_CHAT_IDS).every(sid));
}
async function ownDB(e){
 if(!configured(e))return false;
 const row=await e.DB.prepare('SELECT instance_id FROM gateway_identity WHERE singleton=1').first();
 return row?.instance_id===e.INSTANCE_ID;
}
function allowed(e,c,u,t){
 return list(e.ALLOWED_CHAT_IDS).includes(c) && list(e.ALLOWED_USER_IDS).includes(u)
 && (t!=='private'||c===u);
}
function unwrap(m,e){
 let text=typeof m.text==='string'?m.text.trim():'';
 if(!text||text.length>4000)return null;
 const uname=e.BOT_USERNAME.toLowerCase();
 const cmd=text.match(/^\/ask(?:@([A-Za-z0-9_]+))?(?:\s+|$)/i);
 if(cmd){
   if(cmd[1]&&cmd[1].toLowerCase()!==uname)return null;
   if(m.chat.type!=='private'&&!cmd[1])return null;
   return text.slice(cmd[0].length).trim()||null;
 }
 // Other commands are not work requests.
 if(text.startsWith('/'))return null;
 const mention=text.match(/^@([A-Za-z0-9_]+)(?:[\s,:]+|$)/);
 if(mention){
   if(mention[1].toLowerCase()!==uname)return null;
   return text.slice(mention[0].length).trim()||null;
 }
 const alias=(e.BOT_ALIAS||'').trim();
 for(const prefix of [alias+'아',alias+'야',alias]){
   if(alias&&text.startsWith(prefix)&&/^[\s,:]/.test(text.slice(prefix.length,prefix.length+1))){
     return text.slice(prefix.length).replace(/^[\s,:]+/,'').trim()||null;
   }
 }
 if(m.chat.type==='private')return text;
 if(String(m.reply_to_message?.from?.id)===e.BOT_ID && m.reply_to_message?.from?.is_bot===true)return text;
 return null;
}
async function webhook(req,e){
 if(!validSecret(e.WEBHOOK_SECRET)||!same(req.headers.get('X-Telegram-Bot-Api-Secret-Token'),e.WEBHOOK_SECRET))
   return err('unauthorized',401);
 if(!enabled(e))return err('disabled',503);
 if(!await ownDB(e))return err('unconfigured',503);
 const b=await req.json();
 const m=b?.message;
 if(!Number.isSafeInteger(b?.update_id)||b.update_id<0||!m||!m.from||
 m.from.is_bot!==false||m.sender_chat||m.forward_origin||m.forward_date||m.is_automatic_forward||m.via_bot||
 !Number.isSafeInteger(m.from.id)||!Number.isSafeInteger(m.chat?.id)||
 !Number.isSafeInteger(m.message_id)||m.message_id<=0||
 !['private','group','supergroup'].includes(m.chat.type))return out({ok:true,ignored:true});
 const c=String(m.chat.id),u=String(m.from.id),t=m.chat.type;
 if(!allowed(e,c,u,t))return out({ok:true,ignored:true});
 const text=unwrap(m,e);
 if(!text)return out({ok:true,ignored:true});
 let parent=null;
 const reply=m.reply_to_message;
 if(reply?.from?.is_bot===true&&String(reply.from.id)===e.BOT_ID&&Number.isSafeInteger(reply.message_id)){
    parent=await e.DB.prepare(
      "SELECT id FROM gateway_tasks WHERE chat_id=? AND user_id=? AND telegram_message_id=? AND status='completed' AND delivery_state='sent'"
    ).bind(c,u,reply.message_id).first();
 }
 const result=await e.DB.prepare(
  "INSERT INTO gateway_tasks(id,source,update_id,chat_id,user_id,message_id,chat_type,request_text,parent_task_id,created_at) VALUES(?,'telegram',?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING"
 ).bind(crypto.randomUUID(),b.update_id,c,u,m.message_id,t,text,parent?.id??null,now()).run();
 return out({ok:true,queued:result.meta.changes===1});
}
async function claim(e){
 const t=now(),tok=crypto.randomUUID();
 // Atomic claim. Expired processing tasks are never requeued automatically.
 const users=list(e.ALLOWED_USER_IDS),chats=list(e.ALLOWED_CHAT_IDS);
 const sql="UPDATE gateway_tasks SET status='processing',claim_token=?,lease_until=? WHERE id=(SELECT id FROM gateway_tasks WHERE status='pending' AND (source='internal' OR (chat_id IN ("+chats.map(()=>'?').join(',')+") AND user_id IN ("+users.map(()=>'?').join(',')+") AND (chat_type!='private' OR chat_id=user_id))) ORDER BY created_at,id LIMIT 1) AND status='pending' RETURNING id,source,chat_id,user_id,chat_type,request_text,parent_task_id,claim_token,lease_until";
 const task=await e.DB.prepare(sql).bind(tok,t+3600,...chats,...users).first();
 if(!task)return err('no_pending_task',409);
 if(task.parent_task_id){
   const p=task.source==='internal'
     ? await e.DB.prepare("SELECT request_text,result FROM gateway_tasks WHERE id=? AND source='internal' AND status='completed'").bind(task.parent_task_id).first()
     : await e.DB.prepare("SELECT request_text,result FROM gateway_tasks WHERE id=? AND chat_id=? AND user_id=? AND status='completed' AND delivery_state='sent'").bind(task.parent_task_id,task.chat_id,task.user_id).first();
   if(p)task.reply_context={request_text:p.request_text.slice(0,1500),result:p.result.slice(0,1500)};
 }
 return out({ok:true,task});
}
async function finish(req,e,status){
 const b=await req.json();
 const field=status==='completed'?'result':'error',value=b?.[field];
 if(!validUuid(b?.task_id)||!validUuid(b?.claim_token)||typeof value!=='string'||!value.trim()||value.length>3500)
   return err('invalid_input',400);
 const row=await e.DB.prepare("SELECT id,source,chat_id,user_id,chat_type,message_id FROM gateway_tasks WHERE id=? AND status='processing' AND claim_token=? AND lease_until>?").bind(b.task_id,b.claim_token,now()).first();
 if(!row||(row.source!=='internal'&&!allowed(e,row.chat_id,row.user_id,row.chat_type)))return err('task_unavailable',409);
 if(row.source==='internal'){
   // Internal orchestration: store result in D1 only, never send to Telegram.
   const done=await e.DB.prepare("UPDATE gateway_tasks SET status=?,result=?,completed_at=?,claim_token=NULL,lease_until=NULL,delivery_state='none' WHERE id=? AND status='processing' AND claim_token=? AND lease_until>? RETURNING id").bind(status,value,now(),b.task_id,b.claim_token,now()).first();
   if(!done)return err('task_unavailable',409);
   return out({ok:true,status,source:'internal',telegram_sent:false,delivery_state:'none'});
 }
 // Claim terminal transition and send attempt in one statement. No second sender.
 const task=await e.DB.prepare("UPDATE gateway_tasks SET status=?,result=?,completed_at=?,claim_token=NULL,lease_until=NULL,delivery_state='sending' WHERE id=? AND status='processing' AND claim_token=? AND lease_until>? RETURNING id,chat_id,message_id").bind(status,value,now(),b.task_id,b.claim_token,now()).first();
 if(!task)return err('task_unavailable',409);
 let sent=false,msgId=null;
 try{
   const response=await fetch('https://api.telegram.org/bot'+e.BOT_TOKEN+'/sendMessage',{
     method:'POST',headers:{'Content-Type':'application/json'},
     body:JSON.stringify({chat_id:task.chat_id,text:value,reply_parameters:{message_id:task.message_id,allow_sending_without_reply:false}}),
     redirect:'error',signal:AbortSignal.timeout(15000)
   });
   const result=await response.json();
   if(response.ok&&result?.ok===true&&Number.isSafeInteger(result.result?.message_id)&&String(result.result?.chat?.id)===task.chat_id){sent=true;msgId=result.result.message_id;}
 }catch{}
 // A crash after sending leaves 'sending'; it is manual-review only, not a retry.
 await e.DB.prepare("UPDATE gateway_tasks SET delivery_state=?,telegram_message_id=? WHERE id=? AND delivery_state='sending'").bind(sent?'sent':'uncertain',msgId,task.id).run();
 return out({ok:true,status,telegram_sent:sent,delivery_state:sent?'sent':'uncertain'});
}
async function enqueue(req,e){
 // Internal orchestration only. Separate key; Telegram allowlist is not consulted or bypassed for telegram rows.
 if(!validSecret(e.INTERNAL_API_KEY)||!same(req.headers.get('Authorization'),'Bearer '+e.INTERNAL_API_KEY))return err('unauthorized',401);
 if(!enabled(e))return err('disabled',503);
 if(!await ownDB(e))return err('unconfigured',503);
 const b=await req.json();
 const text=typeof b?.request_text==='string'?b.request_text.trim():'';
 if(!text||text.length>4000)return err('invalid_input',400);
 let parent=null;
 if(b.parent_task_id!==undefined&&b.parent_task_id!==null){
   if(!validUuid(b.parent_task_id))return err('invalid_input',400);
   parent=b.parent_task_id;
 }
 let reqId=null;
 if(b.request_id!==undefined&&b.request_id!==null){
   if(!validUuid(b.request_id))return err('invalid_input',400);
   reqId=b.request_id.toLowerCase();
 }
 const id=crypto.randomUUID();
 const result=await e.DB.prepare(
  "INSERT INTO gateway_tasks(id,source,request_id,request_text,parent_task_id,created_at) VALUES(?,'internal',?,?,?,?) ON CONFLICT DO NOTHING"
 ).bind(id,reqId,text,parent,now()).run();
 if(result.meta.changes===1)return out({ok:true,queued:true,task_id:id,source:'internal'});
 // Idempotent retry with same request_id: return the existing task, never duplicate.
 if(reqId){
   const ex=await e.DB.prepare("SELECT id,status FROM gateway_tasks WHERE request_id=? AND source='internal'").bind(reqId).first();
   if(ex)return out({ok:true,queued:false,task_id:ex.id,status:ex.status,source:'internal'});
 }
 return err('enqueue_conflict',409);
}
async function internalResult(req,e){
 if(!validSecret(e.INTERNAL_API_KEY)||!same(req.headers.get('Authorization'),'Bearer '+e.INTERNAL_API_KEY))return err('unauthorized',401);
 if(!await ownDB(e))return err('unconfigured',503);
 const id=new URL(req.url).searchParams.get('task_id');
 if(!validUuid(id))return err('invalid_input',400);
 const r=await e.DB.prepare("SELECT id,status,result,delivery_state,created_at,completed_at FROM gateway_tasks WHERE id=? AND source='internal'").bind(id).first();
 if(!r)return err('task_unavailable',404);
 return out({ok:true,task:r});
}
export default {async fetch(req,e){
 try{
  const p=new URL(req.url).pathname;
  if(p==='/health'&&req.method==='GET'){
   let ok=false;try{ok=await ownDB(e);}catch{}
   return out({ok,version:VERSION,database:ok?'connected':'unconfigured',enabled:enabled(e)},ok?200:503);
  }
  if(p==='/telegram/webhook'&&req.method==='POST')return await webhook(req,e);
  if(p==='/signal'&&req.method==='GET'){
   if(!enabled(e))return out({pending:false});
   if(!await ownDB(e))return err('unconfigured',503);
   // Public, credential-free liveness: no ID, text or user details.
   const u=list(e.ALLOWED_USER_IDS),c=list(e.ALLOWED_CHAT_IDS);
   const row=await e.DB.prepare("SELECT 1 AS pending FROM gateway_tasks WHERE status='pending' AND (source='internal' OR (chat_id IN ("+c.map(()=>'?').join(',')+") AND user_id IN ("+u.map(()=>'?').join(',')+") AND (chat_type!='private' OR chat_id=user_id))) LIMIT 1").bind(...c,...u).first();
   return out({pending:!!row});
  }
  if(p==='/api/enqueue'&&req.method==='POST')return await enqueue(req,e);
  if(p==='/api/result'&&req.method==='GET')return await internalResult(req,e);
  if(!validSecret(e.API_KEY)||!same(req.headers.get('Authorization'),'Bearer '+e.API_KEY))return err('unauthorized',401);
  if(!await ownDB(e))return err('unconfigured',503);
  if(p==='/api/status'&&req.method==='GET'){
   const id=new URL(req.url).searchParams.get('task_id');
   if(!validUuid(id))return err('invalid_input',400);
   const r=await e.DB.prepare("SELECT id,source,chat_id,user_id,chat_type,status,lease_until,delivery_state,telegram_message_id FROM gateway_tasks WHERE id=?").bind(id).first();
   if(!r||(r.source!=='internal'&&!allowed(e,r.chat_id,r.user_id,r.chat_type)))return err('task_unavailable',404);
   return out({ok:true,task:{id:r.id,source:r.source,status:r.status,lease_until:r.lease_until,delivery_state:r.delivery_state,telegram_message_id:r.telegram_message_id}});
  }
  if(!enabled(e))return err('disabled',503);
  if(p==='/api/claim'&&req.method==='POST')return await claim(e);
  if(p==='/api/complete'&&req.method==='POST')return await finish(req,e,'completed');
  if(p==='/api/fail'&&req.method==='POST')return await finish(req,e,'failed');
  return err('not_found',404);
 }catch(e){return err(e instanceof SyntaxError?'invalid_json':'internal_error',e instanceof SyntaxError?400:503);}
}};
