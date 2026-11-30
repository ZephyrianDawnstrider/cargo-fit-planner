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
  let assigned=null, restored=null, unitAtRowRestore=null;
  const unitLabels=[control(),control()];
  unitLabels.forEach(label=>{label.textContent='mm';});
  const headings=['Length','Width','Height','Door width'].map(text=>({textContent:text+' (mm)',dataset:{dimensionHeading:text}}));
  const prompts=[];
  if(button) button.dataset.destination='/multi/?from=single';
  const context={
    document:{
      getElementById(id){return ({
        'copy-cargo-to-multi':button, 'planner-draft-feedback':feedback, 'multi-copy-csv':single?null:csv,
        'multi-submitted-result':result?{}:null,
      })[id]??null;},
      querySelector:()=>link, querySelectorAll:selector=>({
        '[data-editor-unit]':unitLabels, '[data-dimension-heading]':headings,
      })[selector]??[link],
    },
    window:{location:{search,assign(value){assigned=value;}},confirm(message){prompts.push(message);return confirmReplacement;}},
    sessionStorage:{getItem(key){return storage.get(key)??null;},setItem(key,value){if(blocked)throw Error('blocked');storage.set(key,value);}},
    URLSearchParams, TextEncoder, Event, rowBody:{rows:[{querySelector:()=>({value:'OWN'})}]}, columns:['item_id'], booleanColumns:[],
    sourceMode:mode, dimensionUnit:unit, csvEditor:csv, manualCsv:()=>'item_id\nOWN\n', setManualRows:rows=>{restored=rows;unitAtRowRestore=unit.value;}, labelCargoRows:()=>{},
    setCsvMode:()=>{},
  };
  vm.runInNewContext(section+script,context);
  return {button, feedback, csv, link, unit, assigned:()=>assigned, restored:()=>restored, unitAtRowRestore:()=>unitAtRowRestore, unitLabels, headings, prompts};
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
