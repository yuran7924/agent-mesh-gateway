import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import worker from '../worker/index.js';
const db=new DatabaseSync(':memory:');
db.exec(readFileSync(new URL('../worker/schema.sql',import.meta.url),'utf8'));
const identity=crypto.randomUUID();
db.prepare('INSERT INTO gateway_identity VALUES(1,?)').run(identity);
const D1={prepare(sql){const q=db.prepare(sql);let args=[];return {bind(...v){args=v;return this},async first(){return q.get(...args)??null},async run(){const r=q.run(...args);return {meta:{changes:Number(r.changes)}}}}}};
const env={DB:D1,ENABLE_GATEWAY:'true',INSTANCE_ID:identity,BOT_ID:'90001',BOT_USERNAME:'FixtureBot',BOT_TOKEN:'90001:fixture',API_KEY:'a'.repeat(40),WEBHOOK_SECRET:'b'.repeat(40),INTERNAL_API_KEY:'c'.repeat(40),ALLOWED_USER_IDS:'123',ALLOWED_CHAT_IDS:'123'};
let telegramCalls=0;
globalThis.fetch=async()=>{telegramCalls++;return Response.json({ok:true,result:{message_id:1,chat:{id:123}}});};
let count=0;const check=(n,c)=>{assert.ok(c,n);console.log(n+' PASS');count++};
async function req(path,{method='GET',body,key}={}){
 const headers={};if(key)headers.Authorization='Bearer '+key;
 const r=await worker.fetch(new Request('https://gateway.example'+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body)}),env);
 return {code:r.status,body:await r.json()};
}
const rows=()=>db.prepare('SELECT * FROM gateway_tasks').all();
// auth separation
check('enqueue without key refused',(await req('/api/enqueue',{method:'POST',body:{request_text:'x'}})).code===401);
check('enqueue with helper API_KEY refused',(await req('/api/enqueue',{method:'POST',body:{request_text:'x'},key:env.API_KEY})).code===401);
check('enqueue empty text refused',(await req('/api/enqueue',{method:'POST',body:{request_text:'  '},key:env.INTERNAL_API_KEY})).code===400);
check('no rows after refusals',rows().length===0);
// enqueue + idempotency
const rid=crypto.randomUUID();
const e1=await req('/api/enqueue',{method:'POST',body:{request_text:'내부 지시',request_id:rid},key:env.INTERNAL_API_KEY});
check('enqueue queued',e1.code===200&&e1.body.queued===true&&e1.body.source==='internal');
const e2=await req('/api/enqueue',{method:'POST',body:{request_text:'내부 지시',request_id:rid},key:env.INTERNAL_API_KEY});
check('enqueue idempotent same task',e2.body.queued===false&&e2.body.task_id===e1.body.task_id&&rows().length===1);
check('internal row has null telegram fields',rows()[0].source==='internal'&&rows()[0].chat_id===null&&rows()[0].update_id===null);
check('signal sees internal pending',(await req('/signal')).body.pending===true);
// result before completion: no result yet, internal key only
check('result requires internal key',(await req('/api/result?task_id='+e1.body.task_id,{key:env.API_KEY})).code===401);
const r0=await req('/api/result?task_id='+e1.body.task_id,{key:env.INTERNAL_API_KEY});
check('result pending no result',r0.body.task.status==='pending'&&r0.body.task.result===null);
// claim via helper API_KEY (unchanged path)
const cl=await req('/api/claim',{method:'POST',body:{},key:env.API_KEY});
check('claim internal task',cl.code===200&&cl.body.task.source==='internal'&&cl.body.task.request_text==='내부 지시');
const t=cl.body.task;
const fin=await req('/api/complete',{method:'POST',body:{task_id:t.id,claim_token:t.claim_token,result:'내부 결과'},key:env.API_KEY});
check('complete internal no telegram',fin.body.telegram_sent===false&&fin.body.delivery_state==='none'&&telegramCalls===0);
check('duplicate complete blocked',(await req('/api/complete',{method:'POST',body:{task_id:t.id,claim_token:t.claim_token,result:'again'},key:env.API_KEY})).code===409&&telegramCalls===0);
const r1=await req('/api/result?task_id='+t.id,{key:env.INTERNAL_API_KEY});
check('result stored in D1',r1.body.task.status==='completed'&&r1.body.task.result==='내부 결과');
const st=await req('/api/status?task_id='+t.id,{key:env.API_KEY});
check('status internal no result leak',st.body.task.source==='internal'&&!('result' in st.body.task)&&!('claim_token' in st.body.task));
// fail path also internal
const e3=await req('/api/enqueue',{method:'POST',body:{request_text:'실패 건'},key:env.INTERNAL_API_KEY});
const cl2=await req('/api/claim',{method:'POST',body:{},key:env.API_KEY});
const ff=await req('/api/fail',{method:'POST',body:{task_id:cl2.body.task.id,claim_token:cl2.body.task.claim_token,error:'내부 오류'},key:env.API_KEY});
check('fail internal no telegram',ff.body.status==='failed'&&ff.body.telegram_sent===false&&telegramCalls===0);
// request_id case-insensitive idempotency
const rid2=crypto.randomUUID();
const e4=await req('/api/enqueue',{method:'POST',body:{request_text:'대문자 멱등',request_id:rid2.toUpperCase()},key:env.INTERNAL_API_KEY});
const e5=await req('/api/enqueue',{method:'POST',body:{request_text:'대문자 멱등',request_id:rid2},key:env.INTERNAL_API_KEY});
check('enqueue request_id case normalized',e4.body.queued===true&&e5.body.queued===false&&e5.body.task_id===e4.body.task_id);
// internal parent chaining reply_context
const cl3=await req('/api/claim',{method:'POST',body:{},key:env.API_KEY});
await req('/api/complete',{method:'POST',body:{task_id:cl3.body.task.id,claim_token:cl3.body.task.claim_token,result:'부모 결과'},key:env.API_KEY});
const e6=await req('/api/enqueue',{method:'POST',body:{request_text:'자식 지시',parent_task_id:e4.body.task_id},key:env.INTERNAL_API_KEY});
const cl4=await req('/api/claim',{method:'POST',body:{},key:env.API_KEY});
check('internal parent reply_context',cl4.body.task.id===e6.body.task_id&&cl4.body.task.reply_context?.result==='부모 결과');
await req('/api/complete',{method:'POST',body:{task_id:cl4.body.task.id,claim_token:cl4.body.task.claim_token,result:'자식 결과'},key:env.API_KEY});
// empty INTERNAL_API_KEY closes internal routes only, telegram paths stay configured
env.INTERNAL_API_KEY='';
check('empty internal key health ok',(await req('/health')).code===200);
check('empty internal key signal ok',(await req('/signal')).body.pending===false);
check('empty internal key enqueue refused',(await req('/api/enqueue',{method:'POST',body:{request_text:'x'},key:''})).code===401);
// migration sanity: old-schema DB -> migration keeps rows
const db2=new DatabaseSync(':memory:');
db2.exec(`CREATE TABLE gateway_tasks (id TEXT PRIMARY KEY, update_id INTEGER NOT NULL UNIQUE, chat_id TEXT NOT NULL, user_id TEXT NOT NULL, message_id INTEGER NOT NULL, chat_type TEXT NOT NULL, request_text TEXT NOT NULL, parent_task_id TEXT, status TEXT NOT NULL DEFAULT 'pending', claim_token TEXT, lease_until INTEGER, result TEXT, delivery_state TEXT NOT NULL DEFAULT 'none', telegram_message_id INTEGER, created_at INTEGER NOT NULL, completed_at INTEGER, UNIQUE(chat_id,message_id));`);
db2.prepare("INSERT INTO gateway_tasks(id,update_id,chat_id,user_id,message_id,chat_type,request_text,created_at) VALUES(?,1,'123','123',1,'private','old',1)").run(crypto.randomUUID());
db2.exec(readFileSync(new URL('../worker/migration-internal.sql',import.meta.url),'utf8'));
const mig=db2.prepare('SELECT source,request_text FROM gateway_tasks').all();
check('migration preserves telegram rows',mig.length===1&&mig[0].source==='telegram'&&mig[0].request_text==='old');
console.log(count+'/'+count+' PASS');
