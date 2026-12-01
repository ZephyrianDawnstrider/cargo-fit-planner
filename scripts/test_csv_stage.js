'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const html=fs.readFileSync(require('node:path').join(__dirname,'../optimization/templates/optimization/mvp.html'),'utf8');
function fixture(accept=false){
  const nodes=new Map();
  function get(id){
    if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',addEventListener(event,fn){this[event]=fn;},focus(){this.focused=true;}});
    return nodes.get(id);
  }
  const csvEditor=get('csv-editor'),sourceMode=get('source-mode'),dimensionUnit=get('dimension-unit');
  sourceMode.value='manual';dimensionUnit.value='cm';get('pack-source').textContent='Packing from: item rows';
  const rows=[{item_id:'TYPED'}],rowBody={children:rows};
  const memory=new Map();
  const context=vm.createContext({document:{getElementById:get},csvEditor,sourceMode,dimensionUnit,rowBody,TextEncoder,crypto:require('node:crypto').webcrypto,
    columns:['item_id'],lengthFactor:{cm:10,mm:1},sessionStorage:{setItem:(k,v)=>memory.set(k,v),getItem:k=>memory.get(k)},
    markDraftChanged(){},manualCsv:()=>'id\nTYPED\n',parseCsvRows:t=>[{item_id:t.split('\n')[1]}],
    parseCsv:t=>t.trim().split('\n').map(x=>[x]),checkCsvDimensionUnits(){},cargoRowValues:x=>x,hasEnteredCargo:x=>x.length>0,
    setDimensionUnit:u=>{dimensionUnit.value=u;},setManualRows:newRows=>{rows.splice(0,rows.length,...newRows);vm.runInContext('useManualMode()',context);},
    window:{confirm:()=>accept}});
  const sections=[
    ['  const csvFeedback=', '  function restoreRoadCapMessage'],
    ["  importRows.addEventListener(","  const pasteOpener"],
  ];
  vm.runInContext("let activeCsv='';"+sections.map(([a,b])=>html.slice(html.indexOf(a),html.indexOf(b))).join('\n'),context);
  return {get,csvEditor,unit:dimensionUnit,rows,run:code=>vm.runInContext(code,context)};
}
test('staging and cancel preserve source, unit, row and focus; activation is explicit',async()=>{
  const f=fixture();
  await f.get('csv-file').change({target:{files:[{name:'crates.csv',size:14,text:async()=>'item_id\nCSV-1\n'}]}});
  assert.equal(f.run('packingCsv()'),'id\nTYPED\n');
  f.get('load-csv-rows').click();
  assert.equal(f.rows[0].item_id,'TYPED');assert.equal(f.unit.value,'cm');
  assert.equal(f.get('load-csv-rows').focused,true);
  assert.equal(f.get('pack-source').textContent,'Packing from: item rows');
  f.get('use-csv').click();
  assert.equal(f.run('packingCsv()'),'item_id\nCSV-1\n');
  f.csvEditor.value='item_id\nCSV-2\n';f.run('stageCsv()');
  assert.throws(()=>f.run('packingCsv()'),/preview changed/);
  f.get('use-item-rows').click();
  assert.equal(f.run('packingCsv()'),'id\nTYPED\n');
  assert.match(f.csvEditor.value,/CSV-2/);
});
test('confirmation replaces rows; a submitted CSV backup restores its separate manual draft',()=>{
  const f=fixture(true);f.csvEditor.value='item_id\nCSV-1\n';f.get('use-csv').click();
  f.run('saveManualBackup()');
  f.rows[0]={item_id:'OTHER'};f.unit.value='mm';
  assert.equal(f.run('restoreManualBackup()'),true);
  assert.equal(f.rows[0].item_id,'TYPED');assert.equal(f.unit.value,'cm');
  f.get('load-csv-rows').click();
  assert.equal(f.rows[0].item_id,'CSV-1');assert.equal(f.unit.value,'mm');
  assert.equal(f.get('pack-source').textContent,'Packing from: item rows');
});
