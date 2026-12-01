const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {runInNewContext} = require('node:vm');
const test = require('node:test');
const template = readFileSync(path.join(__dirname, '../optimization/templates/optimization/mvp.html'), 'utf8');
test('planning reserve and padding buffer are additive without changing container geometry', () => {
  const block=template.split('id="volume-plan"')[1].split('<script>')[1].split('</script>')[0];
  const input=(value,min,max)=>({valueAsNumber:value, checkValidity(){return this.valueAsNumber>=min&&this.valueAsNumber<=max}, addEventListener(_,fn){this.update=fn}});
  const base=input(5,5,99), extra=input(0,0,94), readout={};
  const panel={dataset:{length:5896,width:2350,height:2393}};
  runInNewContext(block,{document:{getElementById:id=>({'volume-plan':panel,'volume-reserve':base,'volume-padding':extra,'volume-plan-readout':readout})[id]}});
  assert.equal(readout.textContent,'33.16 m³ inside · 31.50 m³ after reserve · 29.92 m³ target at 95%.');
  extra.valueAsNumber=5;extra.update();
  assert.equal(readout.textContent,'33.16 m³ inside · 29.84 m³ after reserve · 28.35 m³ target at 95%.');
  base.valueAsNumber=10;base.update();
  assert.equal(readout.textContent,'33.16 m³ inside · 28.18 m³ after reserve · 26.77 m³ target at 95%.');
  base.valueAsNumber=98;base.update();assert.match(readout.textContent,/at or below 99%/);
  base.valueAsNumber=3;base.update();assert.match(readout.textContent,/at least 5%/);
});
test('HS input is on the primary row, text-based, and not required', () => {
  const row=template.split('<template id="cargo-row-template"')[1].split('</template>')[0];
  const beforeDetails=row.split('<details')[0];
  const hs=beforeDetails.match(/<input[^>]*data-field="hs_code"[^>]*>/)?.[0];
  assert.ok(hs); assert.match(hs,/type="text"/); assert.doesNotMatch(hs,/required|maxlength/);
});
