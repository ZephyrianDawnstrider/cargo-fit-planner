'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const script=fs.readFileSync(require('node:path').join(__dirname,'../optimization/templates/optimization/ecb_prefill.js'),'utf8');
function control(value='',name='') {
  const c={value,name,textContent:'',dataset:{},callbacks:{},
    removeAttribute(k){this[k]='';},setAttribute(k,v){this[k]=v;},
    addEventListener(type,fn){this.callbacks[type]=fn;},
    dispatchEvent(event){this.callbacks[event.type]?.(event);},
    input(value){this.value=value;this.dispatchEvent({type:'input'});}
  };return c;
}
function fixture() {
  const el={
    'fx_mode':control('ecb'),'ecb_snapshot':control(),mix_currency:control(),sea_display_currency:control('USD'),
    road_local_per_usd:control('','road_local_per_usd'),sea_display_per_usd:control('','sea_display_per_usd'),
    'road-fx-prefill':control(),'sea-fx-prefill':control(),
  };
  const buttons=[control(),control()];
  el['multi-plan-form']={addEventListener(){},querySelector:s=>buttons[s.includes('"road"')?0:1]};
  let reply,fetches=0;
  const context={document:{getElementById:id=>el[id]}, queueMicrotask,Event,
    fetch(){fetches++;return new Promise(r=>{reply=()=>r({ok:true,json:async()=>({available:true,date:'2026-11-30',rates:{TRY:'40.00000000',EUR:'0.80000000'},snapshot:'signed'})});});}};
  vm.runInNewContext(script,context);
  return {el,deliver:()=>reply(),fetches:()=>fetches};
}
const settle=()=>new Promise(resolve=>setImmediate(resolve));
test('choosing TRY displays the reference but only a user edit submits a manual rate',async()=>{
  const f=fixture();f.el.mix_currency.input('TRY');await settle();f.deliver();await settle();
  const field=f.el.road_local_per_usd;
  assert.equal(field.value,'40.00000000');
  assert.equal(field.name,'');
  assert.equal(f.el.ecb_snapshot.value,'signed');
  assert.match(f.el['road-fx-prefill'].textContent,/2026-11-30/);
  field.input('39.5');
  assert.equal(field.name,'road_local_per_usd');
  assert.match(f.el['road-fx-prefill'].textContent,/Manual override/);
  assert.equal(f.fetches(),1);
});
test('slow FX response never overwrites a typed override or wrong currency',async()=>{
  const f=fixture();f.el.mix_currency.input('TRY');await settle();
  f.el.road_local_per_usd.input('42');f.el.sea_display_currency.input('EUR');await settle();
  f.deliver();await settle();
  assert.equal(f.el.road_local_per_usd.value,'42');
  assert.equal(f.el.sea_display_per_usd.value,'0.80000000');
  assert.equal(f.fetches(),1);
  f.el.fx_mode.value='manual';f.el.fx_mode.dispatchEvent({type:'change'});
  assert.equal(f.el.road_local_per_usd.value,'42');
  assert.equal(f.el.sea_display_per_usd.value,'');
});
