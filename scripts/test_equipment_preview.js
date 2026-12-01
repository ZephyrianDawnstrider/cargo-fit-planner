const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const {runInNewContext} = require('node:vm');
const template = readFileSync(path.join(__dirname, '../optimization/templates/optimization/mvp.html'),'utf8');
const preview = template.slice(template.indexOf('  function renderEquipmentPreview(){'),template.indexOf('  function revealEditorDetails('));
const profiles={20:[5896,2350,2393,2350,2274],40:[12032,2350,2393,2350,2274],high:[12032,2350,2697,2350,2577]};
function page(){
  const nodes=new Map();
  const get=id=>{
    if(!nodes.has(id))nodes.set(id,{dataset:{},attrs:{},hidden:false,
      setAttribute(key,value){this.attrs[key]=value;},toggleAttribute(key,value){this.attrs[key]=value;}});
    return nodes.get(id);
  };
  const select={selectedOptions:[]};
  let measured=null;
  const render=runInNewContext(preview+'\nrenderEquipmentPreview;',
    {document:{getElementById:get},containerSelector:select,customProfileGeometry(){
      if(!measured)throw new Error('incomplete geometry');
      return {inside_mm:{length:measured[0],width:measured[1],height:measured[2]},door_mm:{width:measured[3],height:measured[4]}};
    }});
  const choose=(value,geometry)=>{
    const names=['insideLength','insideWidth','insideHeight','doorWidth','doorHeight'];
    select.selectedOptions=[{value,textContent:value,dataset:Object.fromEntries(names.map((name,i)=>[name,geometry?.[i]]))}];
    render();
  };
  const change=c=>{measured=c;render();};
  return {get,choose,change,polygon:id=>get('equipment-'+id).attrs.points};
}
function extents(poly){
  const p=poly.split(' ').map(x=>x.split(',').map(Number));
  return [0,1].map(i=>Math.max(...p.map(x=>x[i]))-Math.min(...p.map(x=>x[i])));
}
test('published profiles share scale and show differences in length and high-cube height',()=>{
  const p=page();
  p.choose('20std',profiles[20]);
  const floor20=p.polygon('floor');
  p.choose('40std',profiles[40]);
  const floor40=p.polygon('floor'),door40=p.polygon('door'),side40=p.polygon('side');
  assert.ok(extents(floor40)[0]>extents(floor20)[0]*1.75);
  p.choose('40hc',profiles.high);
  assert.ok(Math.abs(extents(p.polygon('floor'))[0]-extents(floor40)[0])<.02);
  assert.ok(extents(p.polygon('side'))[1]>extents(side40)[1]+10);
  assert.ok(extents(p.polygon('door'))[1]>extents(door40)[1]+10);
  assert.match(p.get('equipment-preview-size').textContent,/12032 × 2350 × 2697 mm.*2350 × 2577 mm/);
});
test('custom geometry redraws a real proportion only when valid and never keeps a stale SVG visible',()=>{
  const p=page();
  p.choose('custom_dry');
  assert.equal(p.get('equipment-diagram').attrs.hidden,true);
  p.change([4400,1800,1900,1700,1720]);
  assert.equal(p.get('equipment-diagram').attrs.hidden,false);
  const door=p.polygon('door');
  p.change([4400,1800,1900,1100,1100]);
  assert.notEqual(p.polygon('door'),door);
  p.change([4400,1800,1900,2000,1100]);
  assert.equal(p.get('equipment-diagram').attrs.hidden,true);
});
test('submitted geometry and draft geometry do not compete, but draft remains after cargo-only invalidation',()=>{
  const p=page(), panel=p.get('equipment-preview'), submitted=p.get('submitted-result');
  panel.dataset={submittedId:'20std',submittedGeometry:profiles[20].join(',')};
  p.choose('20std',profiles[20]);
  assert.equal(panel.hidden,true);
  submitted.hidden=true;
  p.choose('20std',profiles[20]);
  assert.equal(panel.hidden,false);
  p.choose('40std',profiles[40]);
  assert.match(p.get('equipment-preview-size').textContent,/12032/);
});
test('HS paste column preserves ASCII leading zeros without mixing goods and DG codes',()=>{
 const core=template.slice(template.indexOf('  const columns='),template.indexOf('  function setManualRows('));
 const parse=template.slice(template.indexOf('  function parsePastedCargo('),template.indexOf("  document.getElementById('apply-paste')"));
 const f=runInNewContext(core+parse+'\nparsePastedCargo;', {rowBody:{children:[]}});
 const headers='item_id\tname\tlength_mm\twidth_mm\theight_mm\tweight_kg\tquantity\tstackable\torientation\ths_code';
 const row='BOX\tCarton\t601\t400\t350\t18\t1\tfalse\tfixed\t';
 assert.equal(f(headers+'\n'+row+'010121','mm',0).parsed[0].hs_code,'010121');
 assert.throws(()=>f(headers+'\n'+row+'１２３４５６','mm',0),/HS code must have exactly six digits/);
});
