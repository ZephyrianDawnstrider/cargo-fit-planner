'use strict';
const assert=require('node:assert/strict');
const test=require('node:test');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const template=fs.readFileSync(path.join(__dirname,'../optimization/templates/optimization/mvp.html'),'utf8');
const section=template.slice(template.indexOf('  function renderDimensionUnit('),template.indexOf("  dimensionUnit.addEventListener('change'"));
const script=fs.readFileSync(path.join(__dirname,'../optimization/templates/optimization/planner_draft.js'),'utf8');
function control(value='') {
  return {value, textContent:'', dataset:{}, clicks:[], addEventListener(type,fn){this[type]=fn;},
    dispatchEvent(event){this.clicks.push(event.type);}};
}
const click = {button:0,preventDefault(){this.prevented=true;}};
function page(storage, search, {single=false, result=false, blocked=false, confirmReplacement=true}={}) {
  const feedback=control(), button=single?control():null, csv=control(single?'':'sample'), link=control(), unit=control('cm'), mode=control('manual');
  const fields={
    container_id:{...control('20std'), options:[{value:'20std'},{value:'40hc'}]},
    max_containers:control('2'),
    packing_watch:{...control(),checked:false},
    mix_cost_scope:control('road'),
    road_delivery:control('PRIVATE DESTINATION'),
    lane_price:control('PRIVATE COST'),
    shipment_reference:control('PRIVATE REFERENCE'),
    quote_amount:control('PRIVATE QUOTE'),
    custom_profile_json:control('PRIVATE PROFILE'),
    allowances_json:control('PRIVATE ALLOWANCE')
  };
  let assigned=null, restored=null, unitAtRowRestore=null;
  const unitLabels=[control(),control()];
  unitLabels.forEach(label=>{label.textContent='mm';});
  const headings=['Length','Width','Height','Door width'].map(text=>({textContent:text+' (mm)',dataset:{dimensionHeading:text}}));
  const prompts=[];
  const roadCap=control(),roadRef=control(),roadConfirm={checked:false};
  if(button) button.dataset.destination='/multi/?from=single';
  const context={
    document:{
      getElementById(id){return ({
        'copy-cargo-to-multi':button, 'planner-draft-feedback':feedback, 'multi-copy-csv':single?null:csv,
        'multi-submitted-result':result?{}:null, 'multi-plan-form':single?null:{elements:{namedItem:name=>fields[name]}},
      })[id]??null;},
      querySelector:()=>link, querySelectorAll:selector=>({
        '[data-editor-unit]':unitLabels, '[data-dimension-heading]':headings,
      })[selector]??[link],
    },
    window:{location:{search,assign(value){assigned=value;}},confirm(message){prompts.push(message);return confirmReplacement;}},
    sessionStorage:{getItem(key){return storage.get(key)??null;},setItem(key,value){if(blocked)throw Error('blocked');storage.set(key,value);}},
    URLSearchParams, TextEncoder, Event, rowBody:{rows:[{querySelector:()=>({value:'OWN'})}]}, columns:['item_id'], booleanColumns:[],
    sourceMode:mode, dimensionUnit:unit, csvEditor:csv, manualCsv:()=>'item_id\nOWN\n', setManualRows:rows=>{restored=rows;unitAtRowRestore=unit.value;}, labelCargoRows:()=>{},
    setCsvMode:()=>{}, packingCsv:()=>'item_id\nOWN\n', activeCsv:'', roadCap,roadRef,restoredRoadCap:false,
    restoreRoadDraft(cap,reference){roadCap.value=cap;roadRef.value=reference;roadConfirm.checked=false;},
  };
  vm.runInNewContext(section+script,context);
  return {button, feedback, csv, link, unit, fields, assigned:()=>assigned, restored:()=>restored, unitAtRowRestore:()=>unitAtRowRestore, unitLabels, headings, prompts, roadCap,roadRef,roadConfirm};
}
test('explicit copy keeps the source draft and restores receiver without submitting',()=>{
  const storage=new Map();
  const single=page(storage,'',{single:true});
  single.button.click();
  assert.equal(single.assigned(),'/multi/?from=single');
  const multi=page(storage,'?from=single');
  assert.equal(multi.csv.value,'item_id\nOWN\n');
  assert.deepEqual(multi.csv.clicks,['input']);
  multi.csv.value='item_id\nMULTI\n'; multi.link.click({...click});
  assert.equal(page(storage,'?restore=multi').csv.value,'item_id\nMULTI\n');
  const returned=page(storage,'?restore=single',{single:true});
  assert.equal(returned.restored()[0].item_id,'OWN');
  assert.equal(returned.unit.value,'cm');
  assert.equal(returned.unit.dataset.previous,'cm');
  assert.equal(returned.unitAtRowRestore(),'cm');
  assert.deepEqual(returned.unitLabels.map(label=>label.textContent),['cm','cm']);
  assert.deepEqual(returned.headings.map(label=>label.textContent),['Length (cm)','Width (cm)','Height (cm)','Door width (cm)']);
});
test('missing handoff does not silently fill sample; submitted result is never overwritten',()=>{
  const storage=new Map();
  assert.equal(page(storage,'?from=single').csv.value,'');
  storage.set('cargo-fit-multi-copy-v1','item_id\nOWN\n');
  assert.equal(page(storage,'?from=single',{result:true}).csv.value,'sample');
});
test('storage refusal keeps original draft in place',()=>{
  const single=page(new Map(),'',{single:true,blocked:true});
  single.button.click();
  assert.equal(single.assigned(),null);
  assert.match(single.feedback.textContent,/current list is unchanged/);
});
test('canceled replacement restores the old draft and leaves it stored',()=>{
  const previous='item_id\nMULTI\n';
  const copied='item_id\nSINGLE\n';
  const storage=new Map([['cargo-fit-multi-draft-v1',previous],['cargo-fit-multi-copy-v1',copied]]);
  const opened=page(storage,'?from=single',{confirmReplacement:false});
  assert.deepEqual(opened.prompts,['Replace the saved multi-container cargo list with cargo copied from the single-container planner? Choose Cancel to keep your saved list.']);
  assert.equal(opened.csv.value,previous);
  assert.equal(storage.get('cargo-fit-multi-draft-v1'),previous);
  assert.equal(storage.get('cargo-fit-multi-copy-v1'),copied);
  assert.match(opened.feedback.textContent,/Copy canceled/);
});
test('confirmed distinct copy applies, but identical or ordinary restores need no prompt',()=>{
  const previous='item_id\nMULTI\n';
  const copied='item_id\nSINGLE\n';
  const storage=new Map([['cargo-fit-multi-draft-v1',previous],['cargo-fit-multi-copy-v1',copied]]);
  const confirmed=page(storage,'?from=single');
  assert.equal(confirmed.prompts.length,1);
  assert.equal(confirmed.csv.value,copied);
  assert.equal(storage.get('cargo-fit-multi-draft-v1'),previous);
  assert.equal(page(storage,'?restore=multi').prompts.length,0);
  storage.set('cargo-fit-multi-draft-v1',copied);
  const identical=page(storage,'?from=single');
  assert.equal(identical.prompts.length,0);
  assert.equal(identical.csv.value,copied);
});

test('multi round trip restores only allowlisted options alongside its own manifest',()=>{
  const storage=new Map();
  const multi=page(storage,'');
  multi.fields.container_id.value='40hc';
  multi.fields.max_containers.value='4';
  multi.fields.packing_watch.checked=true;
  multi.fields.mix_cost_scope.value='both';
  multi.csv.value='item_id\\nMULTI\\n'.replaceAll('\\n','\n');
  multi.link.click({...click});
  const saved=storage.get('cargo-fit-multi-draft-v2');
  assert.doesNotMatch(saved,/PRIVATE/);
  assert.deepEqual(JSON.parse(saved),{manifest:multi.csv.value,containerId:'40hc',maxContainers:'4',watch:true,shipmentMode:'both'});
  const restored=page(storage,'?restore=multi');
  assert.equal(restored.csv.value,multi.csv.value);
  assert.equal(restored.fields.container_id.value,'40hc');
  assert.equal(restored.fields.max_containers.value,'4');
  assert.equal(restored.fields.packing_watch.checked,true);
  assert.equal(restored.fields.mix_cost_scope.value,'both');
  assert.equal(page(storage,'?restore=multi').fields.mix_cost_scope.value,'both');
  assert.equal(page(storage,'').fields.mix_cost_scope.value,'road');
  assert.equal(page(storage,'?demo=loading').fields.mix_cost_scope.value,'road');
  assert.match(restored.feedback.textContent,/not saved/);
  page(storage,'',{single:true}).button.click();
  const copied=page(storage,'?from=single');
  assert.equal(copied.csv.value,'item_id\\nOWN\\n'.replaceAll('\\n','\n'));
  assert.equal(copied.fields.container_id.value,'20std');
  assert.equal(copied.fields.max_containers.value,'2');
  assert.equal(copied.fields.packing_watch.checked,false);
  assert.equal(copied.fields.mix_cost_scope.value,'road');
  const canceled=page(storage,'?from=single',{confirmReplacement:false});
  assert.equal(canceled.csv.value,multi.csv.value);
  assert.equal(canceled.fields.container_id.value,'40hc');
  assert.equal(canceled.fields.max_containers.value,'4');
  assert.equal(canceled.fields.packing_watch.checked,true);
  assert.equal(canceled.fields.mix_cost_scope.value,'both');
  const key='cargo-fit-multi-draft-v2';
  storage.set(key, JSON.stringify({...JSON.parse(saved),shipmentMode:'invalid'}));
  assert.equal(page(storage,'?restore=multi').fields.mix_cost_scope.value,'road');
});

test('a single road cap survives either route back, without copying into multi or restoring confirmation',()=>{
  for(const viaCopy of [false,true]){
    const storage=new Map();
    const single=page(storage,'',{single:true});
    single.roadCap.value='9000';single.roadRef.value='Synthetic route check';single.roadConfirm.checked=true;
    viaCopy?single.button.click():single.link.click({...click});
    assert.ok(!String(storage.get('cargo-fit-multi-copy-v1')).includes('9000'));
    const multi=page(storage,viaCopy?'?from=single':'?restore=multi');
    multi.link.click({...click});
    assert.ok(!storage.get('cargo-fit-multi-draft-v2').includes('Synthetic route check'));
    const returned=page(storage,'?restore=single',{single:true});
    assert.equal(returned.roadCap.value,'9000');
    assert.equal(returned.roadRef.value,'Synthetic route check');
    assert.equal(returned.roadConfirm.checked,false);
    assert.match(returned.feedback.textContent,/Confirm or remove the road cap/);
  }
});
