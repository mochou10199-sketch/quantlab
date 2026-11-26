'use strict';
// Persistent business drafts live inside the encrypted database, never plaintext localStorage.
const draftStorage={owner:null,values:{},queue:Promise.resolve(),timers:{},
 getItem(key){return this.values[key]??null;},
 setItem(key,value){this.values[key]=String(value);clearTimeout(this.timers[key]);this.timers[key]=setTimeout(()=>{delete this.timers[key];this.persist(key,this.values[key]);},500);},
 removeItem(key){delete this.values[key];clearTimeout(this.timers[key]);delete this.timers[key];return this.persist(key,null);},
 persist(key,value){
  const owner=this.owner,epoch=state.authEpoch;
  this.queue=this.queue.catch(()=>{}).then(async()=>{if(state.user?.username!==owner||epoch!==state.authEpoch)return false;await api('/api/security/drafts','POST',{key,value});return epoch===state.authEpoch;});
  this.queue.catch(()=>toast('草稿加密保存失败；当前内容保留在页面内，请重试保存。'));return this.queue;
 },
 async load(){
  const owner=state.user.username;if(this.owner===owner)return;
  const result=await api('/api/security/drafts');this.owner=owner;this.values=result.drafts;
  const legacy=Object.keys(localStorage).filter(key=>key==='quantlab-draft:'+owner||key.startsWith('quantlab-note:'+owner+':'));
  for(const key of legacy){const value=localStorage.getItem(key);if(value!==null){this.values[key]=value;if(await this.persist(key,value))localStorage.removeItem(key);else return;}}
 },
 clear(){Object.values(this.timers).forEach(clearTimeout);this.timers={};this.owner=null;this.values={};}
};
