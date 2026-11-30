const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {runInNewContext} = require('node:vm');
const test = require('node:test');

const template = readFileSync(path.join(__dirname, '../optimization/templates/optimization/mvp.html'), 'utf8');
const core = template.slice(template.indexOf('  const columns='), template.indexOf('  function setManualRows('));
const parser = template.slice(template.indexOf('  function parsePastedCargo('), template.indexOf("  document.getElementById('apply-paste')"));
const {parse, checkCsv, dimensionError, labelRows} = runInNewContext(core + parser + '\n({parse:parsePastedCargo,checkCsv:checkCsvDimensionUnits,dimensionError:dimensionUnitError,labelRows:labelCargoRows});', {rowBody:{children:[]}});
const header = 'item_id\tname\tlength_mm\twidth_mm\theight_mm\tweight_kg\tquantity\tstackable\torientation';
const mmRow = 'BOX\tCarton\t601\t400\t350\t18\t1\tfalse\tfixed';

test('canonical mm header converts exactly into mm, cm or m editor entries', () => {
  for (const [unit, expected] of [['mm','601'],['cm','60.1'],['m','0.601']]) {
    const p = parse('\uFEFF' + header + '\r\n' + mmRow, unit, 1, 'm');
    assert.equal(p.sourceUnit, 'mm');
    assert.equal(p.parsed[0].length_mm, expected);
    assert.equal(p.parsed[0].weight_kg, '18');
    assert.equal(p.parsed[0].stackable, 'false');
    assert.equal(p.parsed[0].orientation, 'fixed');
  }
});

test('headerless dimensions require an independent explicit source unit and roundtrip exactly', () => {
  assert.throws(()=>parse(mmRow, 'cm', 1), /Choose the source dimension unit.*No unit was assumed/);
  const cm = parse(mmRow.replace('601\t400\t350','60.1\t40\t35'), 'm', 1, 'cm');
  const m = parse(mmRow.replace('601\t400\t350','0.601\t0.4\t0.35'), 'mm', 1, 'm');
  assert.deepEqual([cm.sourceUnit, cm.parsed[0].length_mm], ['cm','0.601']);
  assert.deepEqual([m.sourceUnit, m.parsed[0].length_mm], ['m','601']);
  assert.equal(parse(mmRow, 'cm', 1, 'mm').parsed[0].length_mm, '60.1');
});

test('leading decimals equal zero-prefixed decimals without accepting fractional millimetres', () => {
  for (const [source, input, expected] of [['cm','.5','5'],['m','.005','5'],['m','.5','500']]) {
    const leading = parse(mmRow.replace('601',input), 'mm', 0, source);
    const prefixed = parse(mmRow.replace('601','0'+input), 'mm', 0, source);
    assert.deepEqual(leading, prefixed);
    assert.equal(leading.parsed[0].length_mm, expected);
  }
  assert.equal(parse(header+'\n'+mmRow.replace('601','5.000'), 'mm', 0).parsed[0].length_mm, '5');
  for (const [input, unit] of [['.5','mm'],['.05','cm'],['.','cm'],['.0','cm']]) {
    assert.throws(()=>parse(mmRow.replace('601',input), 'mm', 0, unit), /whole number of millimetres/);
  }
  assert.throws(()=>parse(mmRow.replace('601','.5 cm'), 'mm', 0, 'cm'), /unit suffixes/);
  assert.throws(()=>parse(mmRow.replace('601','.5 in'), 'mm', 0, 'cm'), /Imperial dimensions/);
});

test('explicit header allows reordered exact labels but rejects duplicates and ambiguous units', () => {
  const reordered = header.replace('length_mm\twidth_mm','width_mm\tlength_mm');
  assert.equal(parse(reordered+'\n'+mmRow, 'cm', 0).parsed[0].length_mm,'40');
  for (const bad of [header.replace('width_mm','length_mm'), header.replace('width_mm','width_cm'), header.replace('item_id','Item No')]) {
    assert.throws(()=>parse(bad+'\n'+mmRow, 'cm', 0), /header is invalid/);
  }
});

test('blanks and invalid dimension or decision flags are rejected; template fields do not default', () => {
  assert.throws(()=>parse(header, 'cm', 0), /no cargo rows/);
  assert.throws(()=>parse(header + '\n' + mmRow + '\nBAD', 'cm', 0), /row 3.*expected 9/);
  assert.throws(()=>parse(mmRow.replace('601','0.01'), 'cm', 0, 'cm'), /read as cm/);
  assert.throws(()=>parse(header+'\n'+mmRow.replace('601','60.1'), 'cm', 0), /read as mm/);
  assert.throws(()=>parse(mmRow.replace('\tfalse\t','\t\t'), 'mm', 0, 'mm'), /stackable needs an explicit/);
  assert.throws(()=>parse(mmRow.replace(/fixed$/,'diagonal'), 'mm', 0, 'mm'), /orientation must be fixed or yaw/);
  assert.throws(()=>parse(mmRow,'mm',100), /at most 100/);
});

test('existing extended 15-column paste keeps handling fields and rejects DG metadata without flag', () => {
  const row=mmRow+'\tpalletized\ttrue\tfalse\t\t\t';
  const p=parse(row,'mm',0,'mm').parsed[0];
  assert.deepEqual([p.load_unit_type,p.floor_only,p.dg_declaration_reference],['palletized','true',undefined]);
  assert.throws(()=>parse(mmRow+'\tpalletized\ttrue\tfalse\tUN1263\t3\tII','mm',0,'mm'), /requires dangerous-goods status/);
});

test('imperial and mixed units are rejected without partial import or conversion', () => {
  for (const literal of ['12 in', '12in', '5 ft', '2 yards', '5′10″', '20"']) {
    assert.match(dimensionError(literal), /Imperial dimensions/);
    assert.throws(()=>parse(mmRow.replace('601',literal), 'mm', 0, 'mm'), /row 1.*length.*Imperial/);
  }
  assert.throws(()=>parse(header.replace('width_mm','width_in')+'\n'+mmRow,'mm',0), /Imperial dimension headers/);
  assert.throws(()=>parse(header.replace('width_mm','width_cm')+'\n'+mmRow,'mm',0), /Mixed or unsupported/);
  assert.throws(()=>parse(header+'\n'+mmRow.replace('601','601 mm'),'mm',0), /unit suffixes/);
  const csv = header.replaceAll('\t',',')+'\n'+mmRow.replaceAll('\t',',');
  assert.doesNotThrow(()=>checkCsv(csv));
  assert.throws(()=>checkCsv(csv.replace('width_mm','width_ft')), /Imperial dimension headers/);
  assert.throws(()=>checkCsv(csv.replace('width_mm','width_cm')), /Mixed or unsupported/);
  assert.throws(()=>checkCsv(csv.replace('601','601 cm')), /CSV row 2, length_mm: .*unit suffixes/);
});

test('cargo controls announce their current row number and dimension unit without accumulating labels', () => {
  const makeRow = (label, field) => {
    let text = label;
    const cell = {dataset:{}};
    const control = {dataset:{field}, getAttribute:()=>text, setAttribute:(_,next)=>{text=next;}, closest:()=>cell};
    return {querySelectorAll:()=>[control], label:()=>text, cell};
  };
  const rows = [makeRow('Length','length_mm'), makeRow('Length','length_mm'), makeRow('Remove cargo row')];
  labelRows(rows,'mm');
  assert.deepEqual(rows.map(row=>row.label()), ['Row 1: Length (mm)','Row 2: Length (mm)','Row 3: Remove cargo row']);
  rows.shift();
  labelRows(rows,'cm');
  assert.deepEqual(rows.map(row=>row.label()), ['Row 1: Length (cm)','Row 2: Remove cargo row']);
  assert.equal(rows[0].cell.dataset.label, 'Length (cm)');
});

test('paste panel restores the opener to focus when closed and announces disclosure state', () => {
  const attributes = {};
  let focused, sourceUnit = 'cm';
  const elements = Object.fromEntries(['toggle-paste','paste-panel','excel-paste','cancel-paste','paste-source-unit','paste-feedback'].map(id=>[id,{
    setAttribute:(name,value)=>{attributes[name]=value;},
    removeAttribute:name=>{delete attributes[name];},
    addEventListener:(_name,action)=>{elements[id].click=action;},
    focus:()=>{focused=id;}
  }]));
  elements['paste-panel'].hidden=true;
  Object.defineProperty(elements['paste-source-unit'],'value',{set:value=>{sourceUnit=value;}});
  const disclosure = template.slice(template.indexOf('  const pasteOpener='), template.indexOf('  function parsePastedCargo('));
  runInNewContext(disclosure,{document:{getElementById:id=>elements[id]}});
  elements['toggle-paste'].click();
  assert.deepEqual([elements['paste-panel'].hidden,focused,attributes['aria-expanded']], [false,'excel-paste','true']);
  elements['cancel-paste'].click();
  assert.deepEqual([elements['paste-panel'].hidden,focused,attributes['aria-expanded'],sourceUnit], [true,'toggle-paste','false','']);
  elements['toggle-paste'].click();
  elements['toggle-paste'].click();
  assert.deepEqual([elements['paste-panel'].hidden,focused,attributes['aria-expanded']], [true,'toggle-paste','false']);
});

test('missing source unit focuses and marks the unit selector without mutating cargo', () => {
  const el = value => ({value, attrs:{},
    removeAttribute(name){delete this.attrs[name];},
    setAttribute(name,value){this.attrs[name]=value;},
    addEventListener(name,action){this[name]=action;},
    focus(){this.focused=true;},
  });
  const elements = {'excel-paste':el(mmRow), 'paste-source-unit':el(''),
    'apply-paste':el(''), 'paste-feedback':el('')};
  const added=[];
  const apply = template.slice(template.indexOf("  document.getElementById('apply-paste')"),template.indexOf('  function setDimensionUnit('));
  runInNewContext(core+parser+'\naddRow=recordRow;'+apply,{document:{getElementById:id=>elements[id]},
    dimensionUnit:{value:'cm'},rowBody:{children:[]},sourceMode:{},recordRow:row=>added.push(row)});
  elements['apply-paste'].click();
  assert.match(elements['paste-feedback'].textContent,/No unit was assumed/);
  assert.equal(elements['paste-source-unit'].focused,true);
  assert.equal(elements['paste-source-unit'].attrs['aria-invalid'],'true');
  assert.equal(elements['excel-paste'].attrs['aria-invalid'],undefined);
  assert.deepEqual(added,[]);
  elements['paste-source-unit'].value='mm';
  elements['apply-paste'].click();
  assert.equal(elements['paste-source-unit'].attrs['aria-invalid'],undefined);
  assert.equal(added[0].length_mm,'60.1');
});

test('unit switching changes all cargo labels and measured values, but not the Excel source', () => {
  const makeField = (field, value) => {
    const cell = {dataset:{}};
    return {value,dataset:{field},label:'Length',getAttribute(){return this.label;},setAttribute(_,value){this.label=value;},closest:()=>cell,cell};
  };
  const length=makeField('length_mm','601');
  const width=makeField('width_mm','400');
  const height=makeField('height_mm','350');
  const fields={length_mm:length,width_mm:width,height_mm:height};
  const row={querySelector:query=>fields[query.match(/"([^"]+)"/)[1]],querySelectorAll:()=>[length]};
  const rowBody={children:[row],querySelectorAll:()=>[row]};
  const dimensionUnit={value:'mm',dataset:{previous:'mm'}};
  const customLength={value:'5000'}, source={value:'cm'};
  const instruction={textContent:'mm'}, heading={dataset:{dimensionHeading:'Inside length'},textContent:'Inside length (mm)'};
  const document={
    getElementById:id=>id==='paste-source-unit'?source:id==='custom-inside-length'?customLength:{value:''},
    querySelectorAll:query=>query==='[data-editor-unit]'?[instruction]:[heading]
  };
  const switchUnit=template.slice(template.indexOf('  function setDimensionUnit('),template.indexOf("  dimensionUnit.addEventListener('change'"));
  const set=runInNewContext(core+switchUnit+'\nsetDimensionUnit',{document,dimensionUnit,rowBody});
  set('m');
  assert.deepEqual([length.value,customLength.value,instruction.textContent,heading.textContent,length.cell.dataset.label,length.label,source.value],
    ['0.601','5','m','Inside length (m)','Length (m)','Row 1: Length (m)','cm']);
  width.value='4 ft';
  assert.throws(()=>set('cm'),/Cannot convert/);
  assert.deepEqual([length.value,customLength.value,instruction.textContent,length.label],['0.601','5','m','Row 1: Length (m)']);
  width.value='.4';
  set('mm');
  assert.deepEqual([length.value,width.value,customLength.value,length.label],['601','400','5000','Row 1: Length (mm)']);
});
