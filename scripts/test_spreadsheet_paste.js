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

test('cargo controls announce their current row number without accumulating labels', () => {
  const makeRow = label => {
    let text = label;
    const control = {dataset:{}, getAttribute:()=>text, setAttribute:(_,next)=>{text=next;}};
    return {querySelectorAll:()=>[control], label:()=>text};
  };
  const rows = [makeRow('Length'), makeRow('Length'), makeRow('Remove cargo row')];
  labelRows(rows);
  assert.deepEqual(rows.map(row=>row.label()), ['Row 1: Length','Row 2: Length','Row 3: Remove cargo row']);
  rows.shift();
  labelRows(rows);
  assert.deepEqual(rows.map(row=>row.label()), ['Row 1: Length','Row 2: Remove cargo row']);
});
